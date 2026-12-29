"""Offline regressions. No live credentials, clients or network endpoints."""

import io
import json
import secrets
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock, patch

import botocore.session
import load_test as load
import measure
import observe
import requests
import runner as r
from botocore.validate import validate_parameters
from workflow import COOKIE, HOST, Stop

sys.path.insert(0, str(r.ROOT))


def check(svc, op, args):
    validate_parameters(
        args,
        botocore.session.get_session()
        .get_service_model(svc)
        .operation_model(op)
        .input_shape,
    )


class Trial(unittest.TestCase):
    def test_session_and_content(self):
        from app import create_app
        from app.local import demo

        with demo() as (v, pw):
            secret = secrets.token_hex(32)
            servers = [
                create_app(v, secret, node=n * 12).test_client(use_cookies=False)
                for n in "ab"
            ]

            def send(req):
                resp = servers[0].open(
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

            cookie = load.login(send, pw["alex"])
            resp = servers[1].get(
                "/",
                base_url="https://" + HOST,
                headers={"Cookie": COOKIE + "=" + cookie},
            )
            self.assertEqual(
                load.checked(resp.status_code, resp.data, resp.headers["X-Request-ID"])[
                    0
                ],
                200,
            )
            self.assertEqual(load.checked(200, b"login", "a" * 12)[0], -2)
            self.assertEqual(load.checked(302, b"", None), (302, ""))

    def test_windows_and_limits(self):
        with ThreadPoolExecutor(max_workers=3) as p, tempfile.TemporaryDirectory() as d:

            def get(deadline):
                return 200, "a" * 12

            s = load.window(p, get, 5, 1, Path(d), "check", lambda: None)
            self.assertEqual(s["slots"], 5)
            self.assertEqual(len((Path(d) / "check.csv").read_text().splitlines()), 6)
            with self.assertRaises(Stop):
                load.window(p, get, 13, 1, Path(d), "bad", lambda: None)
            with self.assertRaises(Stop):
                load.Dashboard("arbitrary.example")

    def test_sliding_ceiling(self):
        d = load.Dashboard("test.ap-southeast-2.elb.amazonaws.com")
        d.local.conn = Mock()
        d.local.conn.getresponse.return_value.status = 503
        d.local.conn.getresponse.return_value.getheader.return_value = ""
        for _ in range(12):
            self.assertEqual(d(time.monotonic() + 1)[0], 503)
        self.assertEqual(d(time.monotonic() + 1)[0], -1)
        self.assertEqual(d.local.conn.request.call_count, 12)

    def test_nearest_rank(self):
        rows = [[i, 0, 0, 0, i, 200, str(i)] for i in range(1, 101)]
        self.assertEqual(load.stats(rows, 10)["p95_ms"], 95)
        rows[-1][5] = -1
        self.assertTrue(load.accepted(load.stats(rows, 10)))
        rows[-2][5] = 0
        s = load.stats(rows, 10)
        self.assertFalse(load.accepted(s))
        self.assertEqual(
            (s["transport_errors"], s["missed"], s["goodput_rps"]), (1, 1, 9.8)
        )

    def test_mode_is_only_change(self):
        stack = dict(
            StackId="example",
            Parameters=[
                dict(ParameterKey=k, ParameterValue=v)
                for k, v in dict(
                    CapacityMode="fixed", TargetRequests="300", BucketName="safe"
                ).items()
            ],
        )
        args = measure.change_request(stack, "abc")
        check("cloudformation", "UpdateStack", args)
        self.assertTrue(args["UsePreviousTemplate"])
        self.assertEqual(
            [i for i in args["Parameters"] if not i.get("UsePreviousValue")],
            [dict(ParameterKey="CapacityMode", ParameterValue="adaptive")],
        )
        stack["Parameters"][0]["ParameterValue"] = "adaptive"
        with self.assertRaises(Stop):
            measure.change_request(stack, "abc")

    def test_policy_requirements(self):
        cfg = dict(
            TargetValue=300,
            PredefinedMetricSpecification=dict(
                PredefinedMetricType="ALBRequestCountPerTarget", ResourceLabel="label"
            ),
        )
        policies = [
            dict(PolicyType="TargetTrackingScaling", TargetTrackingConfiguration=cfg)
        ]
        measure.validate_policy(policies, "label")
        with self.assertRaises(Stop):
            measure.validate_policy(policies, "other")
        cfg["DisableScaleIn"] = True
        with self.assertRaises(Stop):
            measure.validate_policy(policies, "label")

    def test_missing_target(self):
        row = dict(aligned=True, zones=["a", "c"], desired=3, in_service=3, healthy=2)
        self.assertFalse(observe.stable(row, 3))
        row["healthy"] = 3
        self.assertTrue(observe.stable(row, 3))
        row["zones"] = ["a", "a"]
        self.assertFalse(observe.stable(row, 3))

    def test_telemetry(self):
        cw = Mock()
        ts = datetime.now(UTC)
        cw.get_metric_data.return_value = {
            "MetricDataResults": [
                dict(Id="q0", StatusCode="Complete", Timestamps=[ts], Values=[340])
            ]
        }
        spec = list(
            observe.metric_specs(
                dict(AsgName="test", TargetGroupArn="arn:x:targetgroup/internal"),
                dict(Alb="arn:loadbalancer/app/internal"),
                {"sensitive": "vm1"},
            )
        )
        exported = observe.metrics(cw, spec, ts)
        check("cloudwatch", "GetMetricData", cw.get_metric_data.call_args.kwargs)
        self.assertEqual(exported["RequestCountPerTarget"]["points"][0][-1], 340)
        self.assertNotIn("sensitive", json.dumps(exported))
        self.assertNotIn("internal", json.dumps(exported))
        check(
            "cloudwatch",
            "DescribeAlarmHistory",
            dict(
                AlarmName="a",
                HistoryItemType="StateUpdate",
                StartDate=ts,
                MaxRecords=50,
            ),
        )

    def test_reuse_existing_only(self):
        api = Mock()
        previous = dict(data="olddata", compute="oldcompute", token="ab" * 8)
        prior = dict(
            status="WORKFLOW_VERIFIED",
            release_sha256=r.RELEASE,
            templates=r.PINS,
            retained_data_stack_created=True,
            stored_versions_verified=3,
            grant_removed=True,
            cleanup=dict(status="COMPUTE_REMOVED"),
        )
        mock = Mock()
        mock.CryptUnprotectData.return_value = (None, b'{"alex":"0123456789abcdef"}')
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(r, "OLD", Path(tmp)),
            patch.dict(sys.modules, win32crypt=mock),
            patch.object(r, "client", return_value=api),
            patch.object(r, "validate_data"),
            patch.object(r, "fetch", return_value={"StackStatus": "CREATE_COMPLETE"}),
            patch.object(
                r, "read", side_effect=[previous, prior, prior["cleanup"]] * 2
            ),
        ):
            (Path(tmp) / "demo.dpapi").write_bytes(b"dummy")
            api.get_object.return_value = dict(
                Body=io.BytesIO(r.verify_source.__name__.encode()), VersionId="1"
            )
            with self.assertRaises(Stop):
                r.retained(None, "acct", {})
            api.get_object.return_value = dict(
                Body=io.BytesIO(b"verified"), VersionId="2"
            )
            with patch.object(r, "digest", return_value=r.RELEASE):
                result = {}
                bucket, pw = r.retained(None, "acct", result)
                self.assertTrue(result["retained_release_verified"])
                self.assertNotIn(pw, json.dumps(result))
                self.assertEqual(bucket, "cloudvault-int-" + previous["token"])
            api.put_object.assert_not_called()
            api.create_stack.assert_not_called()

    def test_no_second_create_or_data_stack(self):
        for state, kind in [({"compute_attempt": 1}, "compute"), ({}, "data")]:
            with self.assertRaises(Stop):
                r.deploy(None, "x", state, kind, {}, {})

    def test_comparison_sequence(self):
        from datetime import timedelta
        from types import SimpleNamespace

        def stamp(i):
            return (datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=i)).isoformat()

        def observation(i, n):
            return dict(
                utc=stamp(i),
                desired=n,
                in_service=n,
                healthy=n,
                zones=["a", "c"],
                aligned=True,
            )

        w = Mock()
        w.events = [observation(0, 2)]
        w.out = {"AsgName": "asg"}
        w.asg.describe_policies.return_value = {"ScalingPolicies": []}

        def win(pool, get, rate, length, folder, key, guard, stop):
            if key == "adaptive":
                w.events.append(observation(10, 3))
            if key == "low1":
                w.events.extend(observation(t, 2) for t in range(21, 27))
                self.assertTrue(stop())
            return dict(
                started_utc=stamp(1),
                ended_utc=stamp(20),
                slots=rate * length,
                success=rate * length,
                goodput_rps=rate,
                p95_ms=300,
            )

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(measure, "Watch", return_value=w),
            patch.object(measure, "window", side_effect=win),
            patch.object(measure, "login", return_value="cookie"),
            patch.object(measure, "Dashboard"),
            patch.object(measure, "enable") as enable,
            patch.object(measure, "evidence") as evidence,
        ):
            fake = SimpleNamespace(
                PUBLIC=Path(tmp) / "test",
                inventory=Mock(return_value={}),
                say=Mock(),
                client=Mock(),
                outputs=Mock(),
                save=Mock(),
                plan=Mock(return_value=2),
                remember=Mock(),
            )
            report = {}
            measure.run(
                fake, None, "acct", {"compute": "arn"}, report, {}, "alb", "dummy"
            )
            self.assertTrue(report["capacity_sequence_observed"])
            self.assertTrue(report["t04_client_pass"])
            self.assertEqual(report["windows"]["fixed"]["slots"], 7920)
            enable.assert_called_once()
            evidence.assert_called_once()
            w.close.assert_called_once()

    def test_unchanged_capacity_never_proves_scale_out(self):
        self.assertFalse(
            observe.stable(
                dict(
                    healthy=2, desired=2, in_service=2, aligned=True, zones=["a", "c"]
                ),
                3,
            )
        )
