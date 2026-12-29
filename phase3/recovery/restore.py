"""CloudVault T07 and T08. Fixed historic UTC cut-off. No live cutover."""
# ruff: noqa: E402

import os
import re
import secrets
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from botocore.config import Config
from botocore.exceptions import ClientError

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(ROOT / "resilience"), str(ROOT)]
import costs
import runner as r
import verify
from runner import code, read, save, say
from workflow import Stop, digest, now, require

from app.store import Vault

POINT = datetime(2026, 12, 29, 8, 5, tzinfo=UTC)
HOME = r.OLD.parent / "pitr-20261229"
STATE = HOME / "trial.json"
DONE = HOME / "removed.json"
PUBLIC = ROOT / "private" / "recovery-result.json"
PLAN = PUBLIC.with_name("recovery-preflight.json")
BILL = PUBLIC.with_name("recovery-billing.json")
KINDS = ("users", "documents", "shares")


def prefix(st):
    require(re.fullmatch("[0-9a-f]{24}", st["token"]), "Invalid run token")
    return "cloudvault-pitr-" + st["token"] + "-"


def source(k):
    require(k in KINDS, "Unexpected table")
    return "cloudvault-" + k


def arn(acct, name):
    return "arn:aws:dynamodb:" + r.REGION + ":" + acct + ":table/" + name


def arguments(st, k):
    return dict(
        SourceTableName=source(k),
        TargetTableName=prefix(st) + k,
        RestoreDateTime=POINT,
        BillingModeOverride="PAY_PER_REQUEST",
    )


def desc(db, table):
    try:
        return db.describe_table(TableName=table)["Table"]
    except ClientError as e:
        if e.response["Error"]["Code"] == "ResourceNotFoundException":
            return None
        raise


def owned(st, k, t, acct):
    src = source(k)
    stamp = st["requests"][k]
    name = prefix(st) + k
    require(
        st["point"] == POINT.isoformat()
        and st["account_hash"] == digest(acct.encode())
        and st["start"] <= stamp["at"] <= st["start"] + 300,
        "Scope or clock mismatch",
    )
    require(
        t["TableName"] == name
        and t["TableArn"] == arn(acct, name)
        and name not in r.TABS.values()
        and not t.get("DeletionProtectionEnabled")
        and not t.get("Replicas")
        and t.get("TableId"),
        "Unexpected table identity",
    )
    require(
        -180 <= t["CreationDateTime"].timestamp() - stamp["at"] < 5400,
        "Wrong creation time",
    )
    info = t.get("RestoreSummary") or {}
    if info.get("SourceTableArn"):
        require(info["SourceTableArn"] == arn(acct, src), "Wrong PITR source")
    if info.get("RestoreDateTime"):
        require(info["RestoreDateTime"] == POINT, "Wrong restore point")
    if stamp.get("id"):
        require(t["TableId"] == stamp["id"], "Restored table replaced")
    else:
        require(
            info.get("SourceTableArn") == arn(acct, src)
            and info.get("RestoreDateTime") == POINT,
            "Unconfirmed restore provenance",
        )
    return name


def dbclient(s):
    return s.client(
        "dynamodb",
        config=Config(
            connect_timeout=5,
            read_timeout=25,
            retries={"total_max_attempts": 1},
            ignore_configured_endpoint_urls=True,
        ),
    )


def setup(s, acct, report):
    r.verify_source()
    prev = read(r.OLD / "run.json")
    trial = read(r.PUBLIC)
    require(
        trial.get("release_sha256") == r.RELEASE
        and trial.get("trial_compute_sha256") == r.TRIAL_SHA
        and trial.get("status") == "MEASUREMENTS_COMPLETE"
        and trial.get("fixture_retired")
        and trial.get("fixture_sha256") == verify.FILE
        and trial.get("storage_reference_digest") == verify.REF
        and trial["cleanup"]["status"] == "COMPUTE_REMOVED"
        and not any(trial["cleanup"]["remaining"].values()),
        "Original resilience results required",
    )
    require(read(r.HOME / "done.json") == trial["cleanup"], "Cleanup mismatch")
    times = [
        datetime.fromisoformat(x["utc"])
        for x in trial["checks"]
        if x["check"] == "recipient_read" and x.get("sha256") == verify.FILE
    ]
    require(min(times) < POINT < max(times), "Recovery point not bracketed by reads")
    require(
        datetime.now(UTC) + timedelta(minutes=95) < r.DEADLINE, "Outside trial window"
    )
    report["credit_before"] = r.plan(s)
    cf = r.client(s, "cloudformation")
    stack = r.fetch(cf, prev, "data", acct)
    require(
        stack
        and stack["StackStatus"] == "CREATE_COMPLETE"
        and stack["StackId"] == prev["data"],
        "Retained stack unavailable",
    )
    bucket = "cloudvault-int-" + prev["token"]
    r.validate_data(s, stack, bucket, report)
    resources = r.inventory(cf, stack["StackId"])
    db = dbclient(s)
    require(
        not r.client(s, "elbv2").describe_load_balancers()["LoadBalancers"],
        "Active load balancer. Pause application writes.",
    )
    details = report["sources"] = {}
    for k in KINDS:
        name = source(k)
        table = desc(db, name)
        require(
            table
            and resources[k.title()] == name
            and table["TableArn"] == arn(acct, name)
            and table["BillingModeSummary"]["BillingMode"] == "PAY_PER_REQUEST"
            and table["CreationDateTime"] < POINT
            and table["TableSizeBytes"] <= 16 * 1024**2
            and not table.get("Replicas"),
            "Unexpected source size, date or configuration",
        )
        pitr = db.describe_continuous_backups(TableName=name)[
            "ContinuousBackupsDescription"
        ]["PointInTimeRecoveryDescription"]
        require(
            pitr["PointInTimeRecoveryStatus"] == "ENABLED"
            and pitr["EarliestRestorableDateTime"]
            <= POINT
            <= pitr["LatestRestorableDateTime"],
            "Cut-off unavailable for " + k,
        )
        count = db.scan(TableName=name, Select="COUNT", Limit=101, ConsistentRead=True)
        require(
            count["Count"] <= 100 and not count.get("LastEvaluatedKey"),
            "Unexpected source data volume",
        )
        details[k] = dict(
            items=count["Count"],
            reported_bytes=table["TableSizeBytes"],
            earliest=pitr["EarliestRestorableDateTime"].isoformat(),
            latest=pitr["LatestRestorableDateTime"].isoformat(),
        )
    live = Vault(s, bucket)
    verify.current(live)
    report["rate"] = costs.price(s)
    report["source_retired_before"] = True
    report["source_unchanged_check"] = (
        "same soft-deleted fixture, no grant, same version and synthetic account references"
    )
    return live


def create(db, st, acct, report):
    for k in KINDS:
        require(desc(db, prefix(st) + k) is None, "Restore name collision")
    for k in KINDS:
        require(
            0 <= time.time() - st["start"] < 300 and k not in st["requests"],
            "No repeated or late restore",
        )
        require(desc(db, prefix(st) + k) is None, "Restore target now exists")
        st["requests"][k] = dict(at=time.time())
        save(STATE, st)
        say("Starting isolated restore for " + k)
        try:
            t = db.restore_table_to_point_in_time(**arguments(st, k))[
                "TableDescription"
            ]
        except ClientError as e:
            if e.response["Error"]["Code"] in (
                "TableAlreadyExistsException",
                "ResourceInUseException",
                "TableInUseException",
                "AccessDeniedException",
                "ValidationException",
                "PointInTimeRecoveryUnavailableException",
                "InvalidRestoreTimeException",
            ):
                st["requests"][k]["rejected"] = True
                save(STATE, st)
            raise
        require(
            t["TableArn"] == arn(acct, prefix(st) + k)
            and t["TableName"] == prefix(st) + k,
            "Unexpected restore receipt",
        )
        if t.get("TableId"):
            st["requests"][k]["id"] = t["TableId"]
        save(STATE, st)
        report["restores"][k] = {"accepted": now(), "initial": t["TableStatus"]}
        save(PUBLIC, report)


def wait_for_tables(db, st, acct, report):
    last = None
    last_t = 0
    while time.time() - st["start"] < 65 * 60:
        ready = set()
        for k in KINDS:
            t = desc(db, prefix(st) + k)
            if not t or t["TableStatus"] == "CREATING":
                continue
            owned(st, k, t, acct)
            require(t["TableStatus"] == "ACTIVE", "Restore status " + t["TableStatus"])
            info = t.get("RestoreSummary", {})
            if info.get("RestoreInProgress"):
                continue
            expected = {
                "users": set(),
                "documents": {"OwnerIndex"},
                "shares": {"ShareDocIndex"},
            }[k]
            if {
                i["IndexName"]
                for i in t.get("GlobalSecondaryIndexes", [])
                if i["IndexStatus"] == "ACTIVE"
            } != expected:
                continue
            if not st["requests"][k].get("id"):
                st["requests"][k]["id"] = t["TableId"]
                save(STATE, st)
            report["restores"][k].setdefault("active", now())
            report["restores"][k]["restore_summary_confirmed"] = (
                info.get("SourceTableArn") == arn(acct, source(k))
                and info.get("RestoreDateTime") == POINT
            )
            ready.add(k)
        if ready != last or time.monotonic() - last_t > 55:
            say(f"{len(ready)}/3 restored tables and indexes ready")
            last = ready
            last_t = time.monotonic()
            save(PUBLIC, report)
        if len(ready) == 3:
            return
        time.sleep(12)
    raise Stop("Restore still incomplete after 65 minutes")


def remove(db, acct, st, timeout=960):
    start = time.monotonic()
    pending = {k for k, v in st["requests"].items() if not v.get("rejected")}
    require(pending <= set(KINDS), "Foreign table in record")
    result = {"started": now(), "removed_or_absent": []}
    sent = set()
    while pending and time.monotonic() - start < timeout:
        for k in sorted(pending):
            item = st["requests"][k]
            t = desc(db, prefix(st) + k)
            if not t:
                if k not in sent and time.time() - item["at"] < 120:
                    continue
                pending.remove(k)
                result["removed_or_absent"].append(k)
                continue
            name = owned(st, k, t, acct) if t["TableStatus"] == "ACTIVE" else None
            if name and k not in sent:
                db.delete_table(TableName=name)
                sent.add(k)
        if pending:
            time.sleep(12)
    result.update(
        pending=sorted(pending),
        finished=now(),
        status="UNCONFIRMED"
        if pending
        else "RESTORE_COPIES_REMOVED"
        if result["removed_or_absent"]
        else "NO_COPIES_REQUESTED_OR_ACCEPTED",
    )
    return result


def cleanup(s, acct):
    import msvcrt

    with (HOME / "guard.lock").open("a+b") as f:
        if not f.tell():
            f.write(b"0")
            f.flush()
        for _ in range(990):
            try:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                time.sleep(1)
        else:
            raise Stop("Cleanup already active")
        try:
            if DONE.exists():
                return read(DONE)
            result = remove(dbclient(s), acct, read(STATE))
            if result["status"] != "UNCONFIRMED":
                save(DONE, result)
            return result
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def watch():
    st = read(STATE)
    save(HOME / "ready.json", {"ready": True})
    end = time.monotonic() + max(0, 70 * 60 - (time.time() - st["start"]))
    while time.monotonic() < end:
        if DONE.exists():
            return
        time.sleep(6)
    for _ in range(3):
        try:
            if cleanup(*r.account())["status"] != "UNCONFIRMED":
                return
        except Exception as e:
            save(HOME / "warning.json", {"reason": code(e)})
        time.sleep(30)


def monitor():
    child = subprocess.Popen(
        [sys.executable, str(HERE / "restore.py"), "watch"],
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(40):
        if (HOME / "ready.json").exists() and child.poll() is None:
            return
        time.sleep(0.5)
    raise Stop("Fallback monitor unavailable")


def finish(s, acct, report):
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    say("Checking only the three run-specific recovery copies.")
    try:
        report["cleanup"] = cleanup(s, acct)
    except Exception as e:
        report["cleanup"] = {"status": "UNCONFIRMED", "reason": code(e)}
    report["finished"] = now()
    save(PUBLIC, report)
    say("Cleanup check: " + report["cleanup"]["status"])
    if report["cleanup"]["status"] == "UNCONFIRMED":
        say(
            "Recovery copies may remain. Use bash recovery/start.sh cleanup after this exits."
        )
        return False
    return True


def main(mode):
    require(os.name == "nt" and HOME.is_absolute(), "Use original Windows account")
    if mode == "watch":
        watch()
        return 0
    if mode == "cleanup":
        require(STATE.exists(), "No recovery trial record")
        return (
            0
            if finish(
                *r.account(),
                read(PUBLIC) if PUBLIC.exists() else {"status": "INTERRUPTED"},
            )
            else 2
        )
    if mode == "bill":
        require(DONE.exists(), "Complete recovery cleanup first")
        s, _ = r.account()
        if BILL.exists():
            age = time.time() - BILL.stat().st_mtime
            require(
                age > 20 * 3600, "Keep the last billing snapshot for at least 20 hours"
            )
        save(BILL, costs.snapshot(s))
        say("Billing status: " + read(BILL)["status"])
        return 0
    require(
        mode in ("run", "plan") and not HOME.exists() and not PUBLIC.exists(),
        "One-run guard. Do not repeat. Use cleanup if interrupted.",
    )
    report = dict(
        checked=now(),
        point_utc=POINT.isoformat(),
        region=r.REGION,
        status="PREFLIGHT",
        planned_incremental_usd=1,
        restores={},
    )
    try:
        s, acct = r.account()
        live = setup(s, acct, report)
        before = verify.current(live)
    except Exception as e:
        report.update(status="STOPPED_BEFORE_RESTORE", reason=code(e))
        save(PLAN, report)
        raise
    say("Source, credit, price, time range and previous cleanup checked.")
    if mode == "plan":
        report["status"] = "READ_ONLY_READY"
        save(PLAN, report)
        return 0
    HOME.mkdir(parents=True, exist_ok=False)
    st = dict(
        start=time.time(),
        token=secrets.token_hex(12),
        point=POINT.isoformat(),
        account_hash=digest(acct.encode()),
        requests={},
    )
    save(STATE, st)
    report.update(started=now(), status="IN_PROGRESS")
    save(PUBLIC, report)
    try:
        monitor()
        db = dbclient(s)
        create(db, st, acct, report)
        wait_for_tables(db, st, acct, report)
        recovered = Vault(s, live.bucket, prefix=prefix(st))
        a, _, _ = verify.compare(live, recovered, report)
        report["inventory"] = verify.inventory(recovered, acct, live)
        elapsed = time.time() - st["requests"]["users"]["at"]
        report.update(
            verification_finished=now(),
            seconds_to_verified=round(elapsed, 3),
            within_hour=0 <= elapsed <= 3600,
        )
        say(
            f"Historical document, grant and object checks passed in {elapsed:.1f} seconds."
        )
        save(PUBLIC, report)
        report["dependencies"] = verify.dependencies(recovered, a)
        report["release_sha256"] = r.RELEASE
        report["source_unchanged_after"] = before == verify.current(live)
        require(report["source_unchanged_after"], "Source fixture changed during test")
        report["status"] = (
            "VERIFIED"
            if report["within_hour"] and report["dependencies"]["passed"]
            else "REVIEW_RESULTS"
        )
    except BaseException as e:
        report.update(status="INCOMPLETE", reason=code(e))
        say("Stopped: " + code(e))
    finally:
        ok = finish(s, acct, report)
    if ok:
        report["billing"] = costs.snapshot(s)
        save(PUBLIC, report)
    say("Result: " + report["status"] + " · review phase3/private/recovery-result.json")
    return 0 if ok and report["status"] == "VERIFIED" else 1


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1]))
    except Exception as e:
        say("Stopped: " + code(e))
        sys.exit(2)
