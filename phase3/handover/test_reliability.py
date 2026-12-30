import io
import json
import tarfile
import unittest
from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import Mock, patch

import bundle
import runner
import web


class Reliability(unittest.TestCase):
    def setUp(self):
        self.p = Mock()
        self.p.goto.return_value.status = 200
        self.p.url = web.ORIGIN + "/"
        self.p.locator.return_value.inner_text.return_value = "Documents"
        self.p.locator.return_value.count.return_value = 1
        self.d = {"registration": "REGISTERED_AND_SIGNED_IN"}
        web.watch_errors(self.p, self.d, "owner")
        self.events = {a.args[0]: a.args[1] for a in self.p.on.call_args_list}

    def emit(self, method="GET", status=502):
        self.events["response"](
            Mock(
                status=status,
                url=web.ORIGIN + "/files/" + "f" * 32 + "/1/thumbnail?token=private",
                request=Mock(method=method, resource_type="image"),
                headers={
                    "server": "awselb/2.0",
                    "set-cookie": "private",
                    "x-request-id": "private",
                },
            )
        )

    def verify(self):
        web.handover_check(self.p, self.d, Mock(), Mock())

    def test_gthread_keepalive_and_unchanged_worker_timeout(self):
        with tarfile.open(fileobj=io.BytesIO(bundle.bundle())) as archive:
            real = archive.extractfile("install.sh").read()
        self.assertEqual(real.count(b"--keep-alive 75"), 1)
        self.assertIn(b"--worker-class gthread", real)
        self.assertIn(b"--timeout 60", real)
        self.assertEqual(
            real.replace(b" --keep-alive 75", b""),
            (runner.ROOT / "install.sh").read_bytes().replace(b"\r\n", b"\n"),
        )

    def test_no_secrets_or_paths_in_incident(self):
        self.emit()
        record = self.d["browser_incidents"][0]
        self.assertEqual((record["server"], record["route"]), ("awselb", "thumbnail"))
        for value in ("private", "token=", "f" * 32, web.ORIGIN):
            self.assertNotIn(value, json.dumps(self.d))
        self.assertEqual(web.category(web.ORIGIN + "/secret?private"), "other")

    def test_clean_dashboard(self):
        self.verify()
        web.verify_browser(self.d)
        self.p.wait_for_timeout.assert_called_once_with(3200)
        self.assertEqual(len(self.d["dashboard_probes"]), 2)

    def test_one_read_failure_stays_incomplete_after_two_good_reads(self):
        self.emit()
        self.verify()
        self.assertTrue(self.d["handover_after_502"])
        self.assertEqual(self.p.goto.call_count, 2)
        with self.assertRaises(web.Stop):
            web.verify_browser(self.d)

    def test_no_handover_for_failed_write_or_script(self):
        self.emit("POST")
        with self.assertRaises(web.Stop):
            self.verify()
        self.p.goto.assert_not_called()
        self.d["browser_incidents"][0]["method"] = "GET"
        self.events["pageerror"](Exception("secret"))
        with self.assertRaises(web.Stop):
            self.verify()
        self.assertNotIn("secret", json.dumps(self.d))

    def test_new_error_during_probe_blocks_handover(self):
        self.emit()
        self.p.wait_for_timeout.side_effect = lambda ms: self.emit()
        with self.assertRaises(web.Stop):
            self.verify()
        self.assertNotIn("handover_after_502", self.d)

    def test_requires_verified_account_and_two_successes(self):
        self.emit()
        self.d["registration"] = "STARTED"
        with self.assertRaises(web.Stop):
            self.verify()
        self.d["registration"] = "REGISTERED_AND_SIGNED_IN"
        self.p.goto.side_effect = [Mock(status=200), Mock(status=502)]
        with self.assertRaises(web.Stop):
            self.verify()

    def test_bounded_detail_preserves_totals(self):
        for _ in range(35):
            self.emit()
        self.assertEqual(len(self.d["browser_incidents"]), 30)
        self.assertEqual(self.d["browser_errors"]["http_5xx"]["502"], 35)
        with self.assertRaises(web.Stop):
            self.verify()

    def test_cloudwatch_recheck_is_scoped_and_utc(self):
        t = datetime.now(UTC)
        acct = "000000000000"
        arn = f"arn:aws:elasticloadbalancing:{runner.REGION}:{acct}:loadbalancer/app/test/abcd"
        cleanup = {"status": "COMPUTE_REMOVED", "started_utc": t.isoformat()}
        report = {
            "trial_started_utc": (t - timedelta(minutes=8)).isoformat(),
            "cleanup": cleanup,
            "status": "WEBSITE_CHECKS_PASSED",
        }
        cw = Mock()
        cw.get_metric_statistics.return_value = {
            "Datapoints": [
                {"Timestamp": t.astimezone(timezone(timedelta(hours=8))), "Sum": 1}
            ]
        }
        with (
            patch.object(runner, "read", return_value={"alb": arn}),
            patch.object(runner, "client", return_value=cw),
            patch.object(runner, "say"),
        ):
            runner.delayed_metrics(None, acct, report)
        self.assertEqual(cw.get_metric_statistics.call_args.kwargs["EndTime"], t)
        self.assertEqual(
            report["load_balancer_errors_recheck"]["502"][0]["utc"], t.isoformat()
        )
        self.assertEqual(report["status"], "INCOMPLETE")
        self.assertNotIn(arn, json.dumps(report))

    def test_missing_metric_does_not_overwrite_cleanup_or_failure(self):
        report = {
            "status": "INCOMPLETE",
            "reason": "earlier failure",
            "cleanup": {"status": "COMPUTE_REMOVED"},
        }
        with patch.object(runner, "read", side_effect=OSError("private")):
            runner.delayed_metrics(None, "000000000000", report)
        self.assertEqual(report["metrics_recheck_warning"], "OSError")
        self.assertEqual(report["reason"], "earlier failure")
        self.assertEqual(report["cleanup"]["status"], "COMPUTE_REMOVED")
