"""No AWS calls. Two Flask clients share a Moto vault."""

import json
import secrets
import sys
import time
import unittest
from copy import deepcopy
from unittest.mock import Mock, patch

import botocore.session
import checks
import measure as m
import probe
import requests
import runner as r
from botocore.validate import validate_parameters
from workflow import HOST, Stop

sys.path.insert(0, str(r.ROOT))


def mock_app(v):
    from app import create_app

    secret = secrets.token_hex(32)
    apps = [create_app(v, secret, node=n * 12) for n in "ab"]
    for app in apps:
        app.config["TESTING"] = True
    clients = [app.test_client(use_cookies=False) for app in apps]

    class Sender:
        count = 0

        def __call__(self, req):
            self.count += 1
            resp = clients[self.count % 2].open(
                req.path_url,
                base_url="https://" + HOST,
                headers=dict(req.headers),
                method=req.method,
                data=req.body,
            )
            return (
                resp.status_code,
                requests.structures.CaseInsensitiveDict(resp.headers),
                resp.data,
                "TLSv1.3",
            )

    return Sender(), apps


class Checks(unittest.TestCase):
    def test_real_flask_files_sessions_and_grants(self):
        from app.local import demo

        with demo() as (v, pw):
            talk, apps = mock_app(v)
            log = []
            a, b = [checks.Session(talk, log).login(u, pw) for u in ("alex", "sam")]
            checks.files(a)
            path, body = checks.fixture(a, b)
            self.assertEqual(len(a.nodes()), 2)
            checks.verify(a, b, path, body)
            checks.retire(a, b, path)
            self.assertNotIn(pw["alex"], json.dumps(log))
            self.assertNotIn(a.cookie, json.dumps(log))
            with patch("app.time", time=Mock(return_value=time.time() + 1900)):
                a.hit("expiry", "/diagnostics", 401)

    def test_correct_demo_limit(self):
        from app.local import demo

        with (
            demo() as (v, pw),
            patch("app.store.time", time=Mock(return_value=1234567)),
            patch("checks.time", time=Mock(return_value=1234567)),
        ):
            log = []
            checks.throttle(mock_app(v)[0], pw, log)
            self.assertEqual(
                [x["status"] for x in log if x["check"] == "known_limit"],
                [303] * 6 + [429],
            )

    def test_probe_isolated(self):
        self.assertTrue(probe.limiter())

    def test_bound_signal(self):
        i = "i-" + "1" * 17
        token = "a" * 16
        key = "/cloudvault/resilience/" + r.names(token, "compute")
        signal = m.signal(key, token, i, 100)
        self.assertTrue(probe.selected(signal["Value"], i, 112))
        for who, when in [(i, 146), (i, 0), ("i-" + "2" * 17, 110)]:
            self.assertFalse(probe.selected(signal["Value"], who, when))
        for k in [r.PARAM, key + "other", "idle"]:
            with self.assertRaises(Stop):
                m.signal(k, token, i, 100)
        model = botocore.session.get_session()
        validate_parameters(
            signal,
            model.get_service_model("ssm").operation_model("PutParameter").input_shape,
        )
        x = Mock()
        x.w.asg.terminate_instance_in_auto_scaling_group.return_value = {
            "Activity": {"AutoScalingGroupName": "asg"}
        }
        x.res = {"Asg": "asg"}
        m.Trial.fire(x, "A", i)
        args = x.w.asg.terminate_instance_in_auto_scaling_group.call_args.kwargs
        self.assertEqual(args, dict(InstanceId=i, ShouldDecrementDesiredCapacity=False))
        validate_parameters(
            args,
            model.get_service_model("autoscaling")
            .operation_model("TerminateInstanceInAutoScalingGroup")
            .input_shape,
        )

    def test_no_false_replacement(self):
        for after in [{"A", "B"}, {"A", "C"}, {"C", "D"}, {"B"}, {"B", "C", "D"}]:
            self.assertFalse(m.replacement({"A", "B"}, "A", after))
        self.assertTrue(m.replacement({"A", "B"}, "A", {"B", "C"}))

    def test_only_alb(self):
        rule = dict(
            IpProtocol="tcp",
            FromPort=8000,
            ToPort=8000,
            UserIdGroupPairs=[dict(GroupId="alb")],
        )
        self.assertTrue(m.ingress([rule], "alb"))
        for changes in [
            dict(IpRanges=["any"]),
            dict(FromPort=0),
            dict(UserIdGroupPairs=[]),
            dict(Ipv6Ranges=["any"]),
        ]:
            self.assertFalse(m.ingress([{**rule, **changes}], "alb"))

    def test_stack_bound(self):
        res = dict(Asg="g", TargetGroup="tg", Vpc="v", AppSg="sg", LaunchTemplate="lt")
        out = dict(AsgName="g", TargetGroupArn="tg")
        group = dict(
            AutoScalingGroupName="g",
            TargetGroupARNs=["tg"],
            MinSize=2,
            DesiredCapacity=2,
            MaxSize=3,
            HealthCheckType="ELB",
            HealthCheckGracePeriod=420,
            Instances=[],
        )
        rows = []
        targets = []
        for pos, az in enumerate(r.AZ):
            i = "i-" + str(pos) * 17
            group["Instances"].append(
                dict(
                    InstanceId=i,
                    HealthStatus="Healthy",
                    LifecycleState="InService",
                    LaunchTemplate=dict(LaunchTemplateId="lt"),
                )
            )
            targets.append(
                dict(Target=dict(Id=i, Port=8000), TargetHealth=dict(State="healthy"))
            )
            rows.append(
                dict(
                    InstanceId=i,
                    Placement=dict(AvailabilityZone=az),
                    State=dict(Name="running"),
                    InstanceType="t3.micro",
                    SecurityGroups=[dict(GroupId="sg")],
                    VpcId="v",
                    MetadataOptions=dict(HttpTokens="required"),
                    Tags=[dict(Key="aws:autoscaling:groupName", Value="g")],
                )
            )
        model = botocore.session.get_session()
        for svc, shape, example in [
            ("ec2", "Instance", rows[0]),
            ("autoscaling", "Instance", group["Instances"][0]),
            ("autoscaling", "AutoScalingGroup", group),
        ]:
            self.assertFalse(
                set(example)
                - set(model.get_service_model(svc).shape_for(shape).members)
            )
        self.assertEqual(len(m.safe_pair(group, targets, rows, res, out, r.AZ)), 2)
        for k, v in [
            ("VpcId", "wrong"),
            ("InstanceId", "other"),
            ("SecurityGroups", []),
            ("Placement", rows[1]["Placement"]),
            ("Tags", []),
        ]:
            changed = deepcopy(rows)
            changed[0][k] = v
            with self.assertRaises(Stop):
                m.safe_pair(group, targets, changed, res, out, r.AZ)
        for k, v in [
            ("DesiredCapacity", 3),
            ("HealthCheckType", "EC2"),
            ("SuspendedProcesses", ["replace"]),
        ]:
            with self.assertRaises(Stop):
                m.safe_pair({**group, k: v}, targets, rows, res, out, r.AZ)

    def test_scope_and_grace(self):
        trial = Mock()
        trial.state = {
            "nodes": ["a", "b"],
            "pair_ready": time.time(),
            "attempted": {"A": "a"},
            "completed_A": True,
        }
        trial.r.plan.return_value = 12
        trial.pair.return_value = {"b", "c"}
        for kind, victim in [("A", "a"), ("B", "b"), ("B", "c"), ("B", "a")]:
            with self.assertRaises(Stop):
                m.Trial.safety(trial, kind, {"b", "c"}, victim)

    def test_template_delta(self):
        old = json.loads((r.ROOT / "deploy" / "compute.json").read_text())["Resources"]
        new = json.loads(r.template("compute"))["Resources"]
        self.assertEqual(set(new) - set(old), {"TrialSignal"})
        self.assertEqual(
            {k for k in old if old[k] != new[k]}, {"RuntimeRole", "LaunchTemplate"}
        )
        stmt = new["RuntimeRole"]["Properties"]["Policies"][0]["PolicyDocument"][
            "Statement"
        ][-1]
        self.assertEqual(stmt["Action"], "ssm:GetParameter")
        self.assertIn("parameter${TrialSignal}", stmt["Resource"]["Fn::Sub"])
        data = new["LaunchTemplate"]["Properties"]["LaunchTemplateData"]["UserData"][
            "Fn::Base64"
        ]["Fn::Sub"]
        self.assertLess(len(data.encode()), 14500)
        self.assertNotIn("ssm:SendCommand", data)

    def test_recovery_clock_and_identity(self):
        tr = Mock()
        tr.w.nodes = {"a": "vm1", "b": "vm2", "c": "vm3"}
        tr.w.alb.describe_target_health.return_value = {"TargetHealthDescriptions": []}
        tr.ec2.describe_instances.return_value = {
            "Reservations": [{"Instances": [{"State": {"Name": "terminated"}}]}]
        }
        tr.w.out = {"TargetGroupArn": "tg"}
        for seconds, ok in [(599, True), (600, True), (601, False)]:
            base = r.datetime.now(r.UTC)
            event = {"requested": base.isoformat()}
            tr.w.events = [
                dict(
                    utc=(base + r.timedelta(seconds=seconds)).isoformat(),
                    desired=2,
                    in_service=2,
                    healthy=2,
                    aligned=True,
                    zones=r.AZ,
                    members={"vm2": "InService", "vm3": "InService"},
                )
            ]
            self.assertEqual(
                m.Trial.wait_recovery(tr, {"a", "b"}, "a", event, time.monotonic()),
                {"b", "c"},
            )
            self.assertEqual(event["within_600s"], ok)
        tr.w.events[-1]["members"] = {"vm1": "InService", "vm2": "InService"}
        with (
            patch("measure.time.monotonic", side_effect=[0, 0, 721]),
            self.assertRaises(Stop),
        ):
            m.Trial.wait_recovery(
                tr, {"a", "b"}, "a", {"requested": base.isoformat()}, 0
            )

    def test_scoped_browser_archive(self):
        import tempfile
        import zipfile
        from pathlib import Path

        from pack_results import archive

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "resilience-result.json").write_text(
                '{"cleanup":{"status":"COMPUTE_REMOVED"}}'
            )
            (p / "demo.dpapi").write_text("dummy")
            (p / "run.json").write_text("dummy")
            with patch("builtins.print"):
                archive(p)
            with zipfile.ZipFile(p / "CloudVault_Resilience_Evidence.zip") as z:
                self.assertEqual(z.namelist(), ["resilience-result.json"])

    def test_sample_data(self):
        import load_test as ld

        self.assertEqual(
            ld.checked(200, b"<h1>Documents</h1>Continuity.txt", "a" * 12)[0], 200
        )
        self.assertEqual(ld.checked(200, b"login", "a" * 12)[0], -2)
        rows = [
            [0, 0, 0, 0, n, k, str(n)] for n, k in enumerate([200, 503, 0, -1, 200])
        ]
        summary = ld.stats(rows, 5)
        self.assertEqual(
            (summary["success"], summary["missed"], summary["transport_errors"]),
            (2, 1, 1),
        )

    def test_no_premature_service_stop(self):
        from unittest.mock import MagicMock

        import boto3

        node = "i-" + "2" * 17
        for timer_ok in (True, False):
            fetch = MagicMock()
            fetch.open.return_value.__enter__.return_value.read.side_effect = [
                b"token",
                node.encode(),
            ]
            sess = Mock()
            sess.get_credentials.return_value.method = "iam-role"
            sess.client.return_value.get_parameter.return_value = {
                "Parameter": dict(
                    Name="scope",
                    Type="String",
                    Value=node + ":" + str(int(time.time()) + 40),
                )
            }
            with (
                patch.object(probe.urllib.request, "build_opener", return_value=fetch),
                patch.object(boto3, "Session", return_value=sess),
                patch.object(probe, "limiter", return_value=True),
                patch.object(probe.subprocess, "run") as call,
            ):
                if timer_ok:
                    probe.main("scope")
                    self.assertEqual(call.call_count, 2)
                    self.assertEqual(
                        call.call_args.args[0],
                        ["/usr/bin/systemctl", "stop", "cloudvault.service"],
                    )
                else:
                    call.side_effect = RuntimeError()
                    with self.assertRaises(RuntimeError):
                        probe.main("scope")
                    self.assertEqual(call.call_count, 1)
                self.assertIn("--on-active=240s", call.call_args_list[0].args[0])

    def test_a_then_b_orchestration(self):
        import tempfile
        import threading
        from pathlib import Path
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as tmp:
            t = m.Trial.__new__(m.Trial)
            t.dns = "test.ap-southeast-2.elb.amazonaws.com"
            t.folder = Path(tmp)
            t.state = {}
            t.report = {}
            t.outcomes = {}
            t.res = {"Asg": "g"}
            t.r = Mock()
            t.logs = Mock()
            t.w = Mock()
            t.w.out = {"AsgName": "g"}
            t.w.nodes = {i: "vm" + str(j) for j, i in enumerate("abcd")}
            t.w.events = [
                dict(healthy=2, in_service=2, desired=2, aligned=True, zones=r.AZ)
            ]
            t.save = Mock()
            t.safety = Mock()
            t.fire = Mock()
            ready = threading.Event()

            def traffic(pool, get, rate, length, folder, key, guard, done):
                get.valid = 5
                ready.set()
                for _ in range(200):
                    if done():
                        return dict(success=9, slots=10)
                    time.sleep(0.01)
                raise RuntimeError("timeout")

            t.delay = lambda n: ready.wait(1)

            def recovered(before, victim, event, t0):
                event.update(seconds_to_pair=299, within_600s=True)
                return t.pair()

            t.wait_recovery = recovered
            owner = SimpleNamespace(
                cookie="synthetic",
                nodes=Mock(side_effect=[set("ab"), set("bc"), set("bc"), set("cd")]),
            )
            with (
                patch("measure.window", side_effect=traffic),
                patch("measure.checks.verify"),
                patch("measure.proof", return_value=["ready", "service-stopped"]),
            ):
                for scenario, old, new, victim in [
                    ("A", "ab", "bc", "a"),
                    ("B", "bc", "cd", "b"),
                ]:
                    ready.clear()
                    t.pair = Mock(return_value=set(new))
                    t.w.asg.describe_scaling_activities.return_value = {
                        "Activities": [
                            dict(
                                Description="Terminating EC2 instance: " + victim,
                                Cause="ELB health check" if scenario == "B" else "user",
                                StatusCode="Successful",
                                StartTime=r.datetime.now(r.UTC),
                            )
                        ]
                    }
                    self.assertEqual(
                        t.scenario(
                            scenario, set(old), victim, owner, Mock(), "/x", b"x"
                        ),
                        set(new),
                    )
                    self.assertEqual(t.report["T06" + scenario]["client_failures"], 1)
                    self.assertTrue(t.report["T06" + scenario]["cause_supported"])
