"""Inspect existing control-plane events. No resources, no raw exports."""

# ruff: noqa: E402
import json
import os
import subprocess
import sys
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "recovery"), str(ROOT / "resilience"), str(ROOT)]
import restore as trial
from runner import REGION, account, client, code, read, save, say
from workflow import digest, now, require

RESTORE = "RestoreTableToPointInTime"
DELETE = "DeleteTable"


def instant(x):
    if isinstance(x, datetime):
        return x.astimezone(UTC) if x.tzinfo else None
    if isinstance(x, str):
        x = x.strip()
        try:
            y = datetime.fromisoformat(x.replace("Z", "+00:00"))
            if y.tzinfo:
                return y.astimezone(UTC)
        except ValueError:
            pass
    try:
        v = float(x)
        if v > 10**12:
            v /= 1000
        return datetime.fromtimestamp(v, UTC)
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def match(raw, state, acct, begin, end):
    kind = raw.get("eventName")
    when = instant(raw.get("eventTime"))
    if (
        kind not in (RESTORE, DELETE)
        or raw.get("eventSource") != "dynamodb.amazonaws.com"
        or raw.get("awsRegion") != REGION
        or raw.get("recipientAccountId") != acct
        or not when
        or not begin <= when <= end
        or raw.get("errorCode")
        or raw.get("errorMessage")
    ):
        return None
    p = raw.get("requestParameters") or {}
    response = raw.get("responseElements") or {}
    t = response.get("tableDescription") or {}
    table = p.get("targetTableName" if kind == RESTORE else "tableName") or t.get(
        "tableName"
    )
    for k in trial.KINDS:
        expected = trial.prefix(state) + k
        if table not in (expected, trial.arn(acct, expected)):
            continue
        record = dict(action=kind, utc=when.isoformat(), target_matched=True)
        if t.get("tableName") and t["tableName"] != expected:
            record["target_conflict"] = True
        if t.get("tableId") and state["requests"][k].get("id"):
            record["id_matches"] = t["tableId"] == state["requests"][k]["id"]
        if kind == RESTORE:
            info = t.get("restoreSummary") or {}
            src = trial.source(k)
            source_fields = [
                v
                for v in (
                    p.get("sourceTableName"),
                    p.get("sourceTableArn"),
                    info.get("sourceTableArn"),
                )
                if v
            ]
            record["source_matches"] = (
                all(v in (src, trial.arn(acct, src)) for v in source_fields)
                if source_fields
                else None
            )
            stamps = [
                instant(v)
                for v in (p.get("restoreDateTime"), info.get("restoreDateTime"))
                if v is not None
            ]
            record["time_matches"] = (
                False
                if any(v is not None and v != trial.POINT for v in stamps)
                else True
                if stamps and None not in stamps
                else None
            )
            record["point_utc"] = (
                stamps[0].isoformat() if stamps and stamps[0] else None
            )
            record["latest_requested"] = p.get("useLatestRestorableTime") in (
                True,
                "true",
            )
        return k, record


def collect(ct, state, acct, result):
    begin = instant(result["started"]) - timedelta(minutes=2)
    end = instant(result["finished"]) + timedelta(minutes=2)
    require(
        begin < end
        and end - begin < timedelta(hours=2)
        and abs(begin.timestamp() + 120 - state["start"]) < 60,
        "Wrong audit time window",
    )
    out = {k: [] for k in trial.KINDS}
    seen = set()
    for kind in (RESTORE, DELETE):
        args = dict(
            StartTime=begin,
            EndTime=end,
            LookupAttributes=[dict(AttributeKey="EventName", AttributeValue=kind)],
            MaxResults=50,
        )
        for _ in range(6):
            time.sleep(0.65)
            page = ct.lookup_events(**args)
            for event in page.get("Events", []):
                raw = json.loads(event["CloudTrailEvent"])
                found = match(raw, state, acct, begin, end)
                if found and event["EventId"] not in seen:
                    out[found[0]].append(found[1])
                    seen.add(event["EventId"])
            if not page.get("NextToken"):
                break
            args["NextToken"] = page["NextToken"]
        else:
            raise trial.Stop("Lookup truncated")
    summary = {}
    for k, rows in out.items():
        creates = [v for v in rows if v["action"] == RESTORE]
        deletes = [v for v in rows if v["action"] == DELETE]
        conflicting = any(
            v.get("id_matches") is False
            or v.get("source_matches") is False
            or v.get("time_matches") is False
            or v.get("latest_requested")
            or v.get("target_conflict")
            for v in rows
        )
        exact = (
            len(creates) == 1
            and creates[0]["source_matches"] is True
            and creates[0]["time_matches"] is True
        )
        summary[k] = dict(
            restore="review mismatch"
            if conflicting
            else "source and time matched"
            if exact
            else "incomplete evidence",
            delete_request_seen=bool(deletes),
            events=rows,
        )
    return summary


def git_summary(root):
    def git(*args):
        return subprocess.run(
            ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", *args],
            cwd=root,
            timeout=15,
            capture_output=True,
            check=True,
        ).stdout

    if not git("rev-parse", "--is-inside-work-tree").strip() == b"true":
        return {"status": "unavailable"}
    data = git(
        "status", "--porcelain=v1", "--untracked-files=all", "-z", "--", "."
    ).split(b"\0")
    changes = Counter(
        v[:2].decode("ascii", "replace")
        for v in data
        if v and len(v) > 2 and v[2:3] == b" "
    )
    tracked = git("ls-files", "-z", "--", ".").split(b"\0")
    private = [
        n
        for n in tracked
        if n
        and (
            n.lower().startswith(b"private/")
            or n.lower().endswith((b".dpapi", b"/identity.json", b".pem", b".env"))
        )
    ]
    head = git("rev-parse", "--revs-only", "HEAD").decode().strip() or None
    return dict(
        head=head[:10] if head else None,
        commits_in_current_history=int(git("rev-list", "--count", "HEAD"))
        if head
        else 0,
        phase3_commits=int(git("rev-list", "--count", "HEAD", "--", "."))
        if head
        else 0,
        phase3_tracked_files=sum(bool(n) for n in tracked),
        check_before_sharing=len(private),
        phase3_changes=dict(changes),
    )


def main():
    require(os.name == "nt", "Run in Git Bash on the original Windows computer")
    result = read(trial.PUBLIC)
    report = {
        "checked": now(),
        "source_json_sha256": digest(trial.PUBLIC.read_bytes()),
        "scope": "Prior Sydney restore and deletion requests only",
    }
    try:
        state = read(trial.STATE)
        require(
            state["point"] == trial.POINT.isoformat() == result["point_utc"]
            and result["cleanup"]["status"] == "RESTORE_COPIES_REMOVED"
            and set(state["requests"]) == set(trial.KINDS),
            "Wrong recovery record",
        )
        s, acct = account()
        require(state["account_hash"] == digest(acct.encode()), "Wrong account")
        report["cloudtrail"] = collect(client(s, "cloudtrail"), state, acct, result)
        for k, v in report["cloudtrail"].items():
            say(
                k
                + " · "
                + v["restore"]
                + " · delete request seen "
                + str(v["delete_request_seen"])
            )
    except Exception as e:
        report["lookup_warning"] = code(e)
        say("Lookup warning: " + code(e))
    try:
        report["git"] = git_summary(ROOT)
    except Exception as e:
        report["git"] = {"status": type(e).__name__}
    output = (
        ROOT
        / "private"
        / ("audit-" + datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f") + ".json")
    )
    save(output, report)
    say("Review phase3/private/" + output.name)
    return 1 if "lookup_warning" in report else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        say("Stopped: " + code(e))
        sys.exit(2)
