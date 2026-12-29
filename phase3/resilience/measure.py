"""One fixed ASG, two separate events. No arbitrary instance or hostname arguments."""

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import checks
from load_test import Dashboard, window
from observe import Watch, evidence, stable
from workflow import Stop, digest, network, now, require


def safe_pair(group, targets, rows, res, out, zones):
    require(
        group["AutoScalingGroupName"] == res["Asg"] == out["AsgName"]
        and group["TargetGroupARNs"] == [res["TargetGroup"]] == [out["TargetGroupArn"]]
        and group["DesiredCapacity"] == group["MinSize"] == 2
        and group["MaxSize"] == 3
        and "ELB" in group["HealthCheckType"].split(",")
        and group["HealthCheckGracePeriod"] == 420
        and all(
            x.get("LaunchTemplate", {}).get("LaunchTemplateId") == res["LaunchTemplate"]
            for x in group["Instances"]
        )
        and not group.get("SuspendedProcesses"),
        "Unexpected ASG configuration",
    )
    ids = {
        x["InstanceId"]
        for x in group["Instances"]
        if x["LifecycleState"] == "InService" and x["HealthStatus"].lower() == "healthy"
    }
    require(
        len(group["Instances"]) == len(targets) == len(ids) == len(rows) == 2
        and ids
        == {
            x["Target"]["Id"]
            for x in targets
            if x["TargetHealth"]["State"] == "healthy" and x["Target"]["Port"] == 8000
        }
        and ids == {x["InstanceId"] for x in rows}
        and set(zones) == {x["Placement"]["AvailabilityZone"] for x in rows},
        "Need exactly two healthy controlled targets",
    )
    for row in rows:
        require(
            row["State"]["Name"] == "running"
            and re.fullmatch("i-[a-f0-9]{17}", row["InstanceId"])
            and row["VpcId"] == res["Vpc"]
            and row["InstanceType"] == "t3.micro"
            and [g["GroupId"] for g in row["SecurityGroups"]] == [res["AppSg"]]
            and row["MetadataOptions"]["HttpTokens"] == "required"
            and {v["Key"]: v["Value"] for v in row["Tags"]}.get(
                "aws:autoscaling:groupName"
            )
            == res["Asg"],
            "Unverified VM membership",
        )
    return ids


def ingress(rules, alb):
    return (
        len(rules) == 1
        and rules[0].get("IpProtocol") == "tcp"
        and rules[0].get("FromPort") == rules[0].get("ToPort") == 8000
        and not any(
            rules[0].get(k) for k in ["IpRanges", "Ipv6Ranges", "PrefixListIds"]
        )
        and [p.get("GroupId") for p in rules[0]["UserIdGroupPairs"]] == [alb]
    )


def signal(name, token, instance, stamp):
    require(
        re.fullmatch("[a-f0-9]{16}", token)
        and name == "/cloudvault/resilience/cloudvault-res-compute-" + token
        and re.fullmatch("i-[a-f0-9]{17}", instance),
        "Signal scope",
    )
    return dict(
        Name=name,
        Type="String",
        Value=instance + ":" + str(int(stamp) + 45),
        Overwrite=True,
    )


def replacement(before, victim, after):
    return (
        len(before) == len(after) == 2
        and victim in before
        and victim not in after
        and before - {victim} < after
    )


def proof(logs, instance):
    name = "trial-" + digest(instance.encode())[:16]
    try:
        data = logs.get_log_events(
            logGroupName="/cloudvault/app",
            logStreamName=name,
            startFromHead=True,
            limit=10,
        )
    except logs.exceptions.ResourceNotFoundException:
        return []
    return [
        e["message"]
        for e in data["events"]
        if e["message"]
        in (
            "ready",
            "isolated-limit-pass",
            "isolated-limit-inconclusive",
            "service-stopped",
        )
    ]


class Trial:
    def __init__(self, w, acct, res, dns, pw):
        self.w = w
        self.r = w.r
        self.state = w.state
        self.report = w.report
        self.acct = acct
        self.res = res
        self.dns = dns
        self.pw = pw
        self.talk = network(dns)
        self.root = self.r.PUBLIC.parent
        self.folder = self.root / "resilience-samples"
        self.folder.mkdir(exist_ok=False)
        self.record = self.report["checks"] = []
        self.outcomes = self.report["outcomes"] = {}
        for svc in ["cloudformation", "ec2", "ssm", "logs"]:
            setattr(self, svc, self.r.client(w.s, svc))

    def save(self):
        self.r.save(self.r.PUBLIC, self.report)

    def delay(self, n):
        end = time.monotonic() + n
        while time.monotonic() < end:
            self.w.guard()
            time.sleep(max(0, min(6, end - time.monotonic())))

    def pair(self):
        w = self.w
        w.guard()
        cf = self.cloudformation
        stack = self.r.fetch(cf, self.state, "compute", self.acct)
        require(
            stack
            and stack["StackStatus"] == "CREATE_COMPLETE"
            and self.r.outputs(stack) == w.out
            and self.r.inventory(cf, self.state["compute"]) == self.res,
            "Stack changed",
        )
        base = cf.get_template(
            StackName=self.state["compute"], TemplateStage="Original"
        )["TemplateBody"]
        require(
            (json.loads(base) if isinstance(base, str) else base)
            == json.loads(self.r.template("compute")),
            "Trial template changed",
        )
        require(
            not w.asg.describe_policies(AutoScalingGroupName=w.out["AsgName"])[
                "ScalingPolicies"
            ],
            "Unexpected policy",
        )
        group = w.asg.describe_auto_scaling_groups(
            AutoScalingGroupNames=[w.out["AsgName"]]
        )["AutoScalingGroups"][0]
        targets = w.alb.describe_target_health(TargetGroupArn=w.out["TargetGroupArn"])[
            "TargetHealthDescriptions"
        ]
        rows = [
            x
            for v in self.ec2.describe_instances(
                InstanceIds=[x["InstanceId"] for x in group["Instances"]]
            )["Reservations"]
            for x in v["Instances"]
        ]
        ids = safe_pair(group, targets, rows, self.res, w.out, self.r.AZ)
        sg = self.ec2.describe_security_groups(GroupIds=[self.res["AppSg"]])[
            "SecurityGroups"
        ][0]
        require(
            ingress(sg["IpPermissions"], self.res["AlbSg"]),
            "Direct port isolation not verified",
        )
        self.report["application_ingress"] = "TCP 8000 from ALB security group only"
        attrs = {
            x["Key"]: x["Value"]
            for x in w.alb.describe_target_group_attributes(
                TargetGroupArn=w.out["TargetGroupArn"]
            )["Attributes"]
        }
        require(attrs.get("stickiness.enabled") == "false", "Stickiness not disabled")
        self.report["stickiness"] = False
        for x in rows:
            require(x["InstanceId"] in w.nodes, "Capacity not yet sampled")
        self.report.setdefault("pairs", []).append(
            dict(
                at=now(),
                members={
                    w.nodes[x["InstanceId"]]: x["Placement"]["AvailabilityZone"]
                    for x in rows
                },
            )
        )
        self.r.remember(w.s, cf, self.state["compute"], self.state)
        return ids

    def login(self, user):
        return checks.Session(self.talk, self.record).login(user, self.pw)

    def safety(self, kind, before, victim):
        self.r.alive(self.state, 70)
        require(self.r.plan(self.w.s) >= 1, "Insufficient remaining credit")
        require(
            before == self.pair()
            and victim in before
            and victim in self.state["nodes"]
            and kind in ("A", "B")
            and kind not in self.state.get("attempted", {}),
            "Unverified action or target",
        )
        if kind == "A":
            require(
                before == set(self.state["nodes"]) and not self.state.get("attempted"),
                "Initial pair differs",
            )
        else:
            require(
                self.state.get("completed_A")
                and self.state["attempted"]["A"] != victim
                and time.time() - self.state["pair_ready"] >= 435,
                "Wrong node or grace period",
            )
            require("ready" in proof(self.logs, victim), "Trial helper not ready")
            param = self.ssm.get_parameter(Name=self.res["TrialSignal"])["Parameter"]
            require(
                param["Type"] == "String"
                and param["Value"] == "idle"
                and param["Version"] == 1,
                "Signal changed",
            )
            signal(self.res["TrialSignal"], self.state["token"], victim, time.time())

    def fire(self, kind, victim):
        if kind == "A":
            result = self.w.asg.terminate_instance_in_auto_scaling_group(
                InstanceId=victim, ShouldDecrementDesiredCapacity=False
            )["Activity"]
            require(
                result["AutoScalingGroupName"] == self.res["Asg"],
                "ASG activity mismatch",
            )
        else:
            result = self.ssm.put_parameter(
                **signal(
                    self.res["TrialSignal"], self.state["token"], victim, time.time()
                )
            )
            require(result["Version"] == 2, "Unexpected trial signal version")

    def wait_recovery(self, before, victim, event, t0):
        w = self.w
        alias = w.nodes[victim]
        evidence = event["victim_health"] = []
        while time.monotonic() - t0 < 720:
            w.guard()
            require(w.events[-1]["desired"] == 2, "Desired capacity changed")
            health = w.alb.describe_target_health(
                TargetGroupArn=w.out["TargetGroupArn"]
            )["TargetHealthDescriptions"]
            old = next(
                (h["TargetHealth"] for h in health if h["Target"]["Id"] == victim), {}
            )
            if not evidence or evidence[-1]["state"] != old.get("State", "absent"):
                vm = self.ec2.describe_instances(InstanceIds=[victim])["Reservations"][
                    0
                ]["Instances"][0]["State"]["Name"]
                evidence.append(
                    dict(
                        at=now(),
                        state=old.get("State", "absent"),
                        reason=old.get("Reason"),
                        ec2=vm,
                    )
                )
                self.r.say(alias + " target " + evidence[-1]["state"] + " / VM " + vm)
                self.save()
            last = w.events[-1]
            if (
                last["utc"] >= event["requested"]
                and stable(last, 2)
                and len(last["members"]) == 2
                and alias not in last["members"]
            ):
                ids = {i for i, n in w.nodes.copy().items() if n in last["members"]}
                if replacement(before, victim, ids):
                    event["first_pair_utc"] = last["utc"]
                    elapsed = (
                        datetime.fromisoformat(last["utc"])
                        - datetime.fromisoformat(event["requested"])
                    ).total_seconds()
                    event.update(
                        seconds_to_pair=round(elapsed, 2),
                        within_600s=0 <= elapsed <= 600,
                        new_vm=w.nodes[next(iter(ids - before))],
                    )
                    return ids
            self.delay(4 if time.monotonic() - t0 < 95 else 9)
        raise Stop("No two-target replacement observed within 12 minutes")

    def scenario(self, kind, before, victim, a, b, path, body):
        w = self.w
        checks.verify(a, b, path, body)
        old_nodes = a.nodes()
        event = self.report["T06" + kind] = dict(
            victim=w.nodes[victim], original_labels=len(old_nodes)
        )
        self.safety(kind, before, victim)
        self.save()
        stop = threading.Event()
        get = Dashboard(self.dns)
        get.cookie = a.cookie
        with ThreadPoolExecutor(max_workers=5) as pool:
            task = pool.submit(
                window,
                pool,
                get,
                1,
                810,
                self.folder,
                "T06" + kind,
                w.guard,
                stop.is_set,
            )
            try:
                self.delay(6)
                if task.done():
                    task.result()
                require(
                    not task.done() and get.valid >= 3 and stable(w.events[-1], 2),
                    "Traffic or capacity interrupted",
                )
                self.safety(kind, before, victim)
                require(
                    not task.done() and stable(w.events[-1], 2), "Stop before action"
                )
                self.state.setdefault("attempted", {})[kind] = victim
                self.r.save(self.r.STATE, self.state)
                self.r.say("T06" + kind + " starting on " + w.nodes[victim])
                event["requested"] = now()
                t0 = time.monotonic()
                self.fire(kind, victim)
                event["acknowledged"] = now()
                self.save()
                after = self.wait_recovery(before, victim, event, t0)
                self.delay(14)
                require(self.pair() == after, "Replacement not stable")
                checks.verify(a, b, path, body)
                new_nodes = a.nodes()
                event.update(
                    original_sessions_and_hash=True,
                    changed_process_pair=len(old_nodes) == len(new_nodes) == 2
                    and len(old_nodes & new_nodes) == 1,
                )
                require(not task.done(), "Traffic ended early")
            finally:
                stop.set()
                try:
                    event["traffic"] = task.result()
                finally:
                    get.close()
                    self.save()
        if kind == "B":
            event["probe"] = proof(self.logs, victim)
        acts = w.asg.describe_scaling_activities(
            AutoScalingGroupName=w.out["AsgName"], MaxRecords=30
        )["Activities"]
        event["termination_activities"] = [
            dict(
                status=i["StatusCode"],
                elb_cause=bool(re.search("ELB|load balanc", i.get("Cause", ""), re.I)),
                health_cause="health" in i.get("Cause", "").lower(),
                at=i["StartTime"].isoformat(),
            )
            for i in acts
            if victim in i.get("Description", "")
            and "terminat" in i["Description"].lower()
        ]
        controlled = (
            kind == "A"
            and any(
                i["status"] == "Successful" for i in event["termination_activities"]
            )
        ) or (
            kind == "B"
            and "service-stopped" in event["probe"]
            and any(
                i["elb_cause"] and i["status"] == "Successful"
                for i in event["termination_activities"]
            )
        )
        event["cause_supported"] = controlled
        event["client_failures"] = (
            event["traffic"]["slots"] - event["traffic"]["success"]
        )
        self.outcomes["T06" + kind] = (
            "met recovery target"
            if controlled and event["within_600s"] and event["changed_process_pair"]
            else "review timing, activity or process evidence"
        )
        self.r.say(
            "T06"
            + kind
            + " recovery "
            + str(event["seconds_to_pair"])
            + " s. Valid reads "
            + str(event["traffic"]["success"])
            + "/"
            + str(event["traffic"]["slots"])
        )
        self.save()
        return after

    def run(self):
        r = self.r
        before = self.pair()
        self.state["pair_ready"] = time.time()
        r.save(r.STATE, self.state)
        r.say("Checking file rejection, 10 MiB boundary, round trips and sharing.")
        checks.Session(self.talk, self.record).hit("anonymous", "/diagnostics", 401)
        expiring = self.login("sam")
        start = time.monotonic()
        a, b = self.login("alex"), self.login("sam")
        checks.files(a)
        path, body = checks.fixture(a, b)
        self.report["fixture_sha256"] = digest(body)
        from app.store import Vault, key, read_bytes, version

        vault = Vault(self.w.s, self.state["bucket"])
        doc = path.split("/")[-1]

        def check_storage():
            v = vault.get(vault.d, key(doc, version(1)))
            require(
                v
                and v["sha256"] == digest(body)
                and v["object_key"].startswith("documents/" + doc + "/1/"),
                "Unexpected stored version",
            )
            physical = read_bytes(
                vault.s3.get_object(
                    Bucket=vault.bucket,
                    Key=v["object_key"],
                    VersionId=v["version_id"],
                    ExpectedBucketOwner=self.acct,
                )
            )
            require(physical == body, "S3 version differs")
            return digest((v["object_key"] + "|" + v["version_id"]).encode())

        original = check_storage()
        self.report["storage_reference_digest"] = original
        self.outcomes["T01_boundary"] = "passed"
        nodes = a.nodes()
        self.outcomes["T03"] = (
            "two processes observed" if len(nodes) == 2 else "inconclusive"
        )
        shots = self.report["screenshots"] = []
        try:
            checks.browser(self.dns, a, b, path, self.root / "resilience-ui", shots)
        except Exception as e:
            self.report["screenshot_warning"] = r.code(e)
            r.say("UI capture incomplete. Continuing independent checks.")
        self.save()
        r.say(
            "Checking the shared allowance with the correct demo login in a fresh UTC minute."
        )
        try:
            checks.throttle(self.talk, self.pw, self.record)
            self.report["known_limit"] = checks.log_match(
                self.logs, self.record, self.state["start"], nodes
            )
        except Exception as e:
            self.report["known_limit_warning"] = r.code(e)
        probes = self.report["isolated_VM_tests"] = {
            self.w.nodes[i]: proof(self.logs, i) for i in before
        }
        known = self.report.get("known_limit", {})
        self.outcomes["T02_shared"] = (
            "verified"
            if known.get("matched") == 7
            and known.get("rejected") == 1
            and len(known["accepted_by_process"]) == 2
            and min(known["accepted_by_process"]) > 0
            else "review"
        )
        self.outcomes["T02_local_on_VMs"] = (
            "isolated checks passed"
            if all("isolated-limit-pass" in x for x in probes.values())
            else "review"
        )
        self.save()
        # Pick an original survivor for B, never the new VM still in grace.
        ordered = sorted(before)
        require(all("ready" in x for x in probes.values()), "Signal helpers not ready")
        after = self.scenario("A", before, ordered[0], a, b, path, body)
        require(check_storage() == original, "Stored object changed after termination")
        self.report["T06A"]["storage_reference_unchanged"] = True
        self.state["completed_A"] = True
        r.save(r.STATE, self.state)
        r.say("Allowing health grace and login counters to settle.")
        self.delay(max(65, 440 - (time.time() - self.state["pair_ready"])))
        a, b = self.login("alex"), self.login("sam")
        self.scenario("B", after, ordered[1], a, b, path, body)
        require(check_storage() == original, "Stored version pointer changed")
        self.report["unchanged_storage_reference"] = True
        checks.retire(a, b, path)
        self.report["fixture_retired"] = True
        self.save()
        r.say(
            "Waiting for the original 30-minute session to expire. Keep this PC awake."
        )
        self.delay(max(0, 1815 - (time.monotonic() - start)))
        expiring.hit("expired_session", "/diagnostics", 401)
        self.report["expiry_elapsed_s"] = round(time.monotonic() - start, 2)
        self.login("sam").hit("fresh_control", "/diagnostics")
        self.outcomes["T02_expiry"] = "expired session rejected, fresh session accepted"
        self.save()


def run(r, s, acct, state, report, stack, dns, password):
    res = r.inventory(r.client(s, "cloudformation"), state["compute"])
    require(
        "ScalePolicy" not in res
        and res.get("TrialSignal")
        == "/cloudvault/resilience/" + r.names(state["token"], "compute"),
        "Wrong signal or group mode",
    )
    w = Watch(r, s, state, r.outputs(stack), report)
    w.poll()
    require(stable(w.events[-1], 2), "No stable pair")
    w.thread.start()
    try:
        Trial(w, acct, res, dns, password).run()
    finally:
        w.close()
        evidence(w, res, report)
