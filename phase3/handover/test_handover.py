"""Exercise actual checkpoint code and simulated Windows lock failures without AWS."""

import io
import json
import tempfile
import time
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import bundle
import runner
import web

import records


class Transfer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.local = self.root / "profile"
        self.local.mkdir()
        self.synced = self.root / "OneDrive"
        self.synced.mkdir()
        self.result = self.synced / "handover-result.json"
        for flag, value in [("HOME", self.local), ("PUBLIC", self.result)]:
            p = patch.object(runner, flag, value)
            p.start()
            self.addCleanup(p.stop)

    def test_temporary_lock_retried_without_truncation(self):
        path = self.local / "run.json"
        records.write(path, {"v": 1})
        replace = records.os.replace
        seen = []

        def flaky(src, dst):
            seen.append(runner.read(dst))
            if len(seen) < 3:
                raise PermissionError("busy")
            replace(src, dst)

        with (
            patch.object(records.os, "replace", side_effect=flaky),
            patch.object(time, "sleep"),
        ):
            records.write(path, {"v": 2})
        self.assertEqual(seen, [{"v": 1}] * 3)
        self.assertEqual(runner.read(path), {"v": 2})
        self.assertEqual(list(self.local.iterdir()), [path])

    def test_state_lock_stays_fatal(self):
        with (
            patch.object(records.os, "replace", side_effect=PermissionError()),
            patch.object(time, "sleep"),
            self.assertRaises(PermissionError),
        ):
            runner.save(self.local / "run.json", {})
        self.assertEqual(list(self.local.iterdir()), [])

    def test_synced_folder_never_touched_at_handover(self):
        b, j = Mock(), Mock()
        j.context.pages = [j]
        report = {}

        def close(*args):
            self.assertTrue(
                runner.read(runner.local_report())["interactive"]["announced"]
            )
            j.context.pages = []

        j.wait_for_timeout.side_effect = close
        web.interact(
            b, j, report, Mock(), lambda: runner.checkpoint(report), time.time()
        )
        self.assertTrue(web.completed(report["interactive"]))
        self.assertEqual(list(self.synced.iterdir()), [])

    def test_handover_deferred_under_persistent_lock(self):
        b, j = Mock(), Mock()
        j.context.pages = [j]
        j.wait_for_timeout.side_effect = lambda *_: setattr(j.context, "pages", [])
        report = {}
        with (
            patch.object(
                records.os,
                "replace",
                side_effect=PermissionError(13, "sensitive name", "private/location"),
            ),
            patch.object(time, "sleep"),
        ):
            web.interact(
                b, j, report, Mock(), lambda: runner.checkpoint(report), time.time()
            )
        self.assertTrue(web.completed(report["interactive"]))
        self.assertGreater(report["deferred_checkpoints"], 0)
        self.assertNotIn("sensitive name", json.dumps(report))
        self.assertNotIn("private/location", json.dumps(report))
        with patch.object(runner, "say"):
            runner.finalise(report)
        self.assertEqual(runner.read(self.result), runner.read(runner.local_report()))

    def test_final_copy_fallback(self):
        real = records.write

        def blocked(path, obj):
            if path == self.result:
                raise PermissionError()
            real(path, obj)

        with (
            patch.object(records, "write", side_effect=blocked),
            patch.object(runner, "say"),
        ):
            runner.finalise({"ok": True})
        other = list(self.synced.glob("handover-result-*.json"))
        self.assertEqual(len(other), 1)
        self.assertEqual(runner.read(other[0]), {"ok": True})

    def test_backup_survives_total_sync_failure(self):
        real = records.write

        def blocked(path, obj):
            if path.parent == self.synced:
                raise PermissionError()
            real(path, obj)

        with (
            patch.object(records, "write", side_effect=blocked),
            patch.object(runner, "say"),
        ):
            runner.finalise({"ok": True})
        self.assertEqual(runner.read(runner.local_report()), {"ok": True})
        self.assertFalse(self.result.exists())

    def test_interrupted_uploadfix_record_is_not_a_pass(self):
        self.assertFalse(web.completed({"ready": True, "requested_seconds": 900}))
        self.assertFalse(
            web.completed(
                {
                    "ready": True,
                    "announced": True,
                    "end_reason": "timer_completed",
                    "ended_utc": "x",
                    "elapsed_seconds": 2,
                }
            )
        )

    def test_browser_closed_before_announcement(self):
        b, j = Mock(), Mock()
        j.context.pages = []
        report = {}
        with self.assertRaises(web.Stop):
            web.interact(b, j, report, Mock(), Mock(), time.time())
        self.assertFalse(web.completed(report["interactive"]))
        self.assertFalse(report["interactive"]["ready"])

    def test_read_only_release(self):
        store = Mock()
        store.get_object.return_value = {
            "Body": io.BytesIO(bundle.bundle()),
            "VersionId": "one",
            "ServerSideEncryption": "AES256",
        }
        report = {}
        runner.verify_release(store, "000000000000", "test", report)
        self.assertTrue(report["cloud_release_verified"])
        store.put_object.assert_not_called()

    def test_health_is_minimum_not_instantaneous(self):
        start = datetime.now(UTC)
        cw = Mock()
        cw.get_metric_statistics.return_value = {
            "Datapoints": [{"Timestamp": start, "Minimum": 1}]
        }
        result = runner.health_series(
            cw,
            "arn:example:loadbalancer/app/unit/abc",
            "arn:example:targetgroup/unit/abc",
            start,
            start + timedelta(minutes=3),
        )
        self.assertEqual(result[0]["minimum"], 1)
        self.assertEqual(
            cw.get_metric_statistics.call_args.kwargs["Statistics"], ["Minimum"]
        )
        self.assertNotIn("arn:", json.dumps(result))

    def test_profile_probe(self):
        records.probe(self.local)
        self.assertEqual(list(self.local.iterdir()), [])
        with (
            patch.object(records, "write", side_effect=PermissionError()),
            self.assertRaises(PermissionError),
        ):
            records.probe(self.local)
        self.assertEqual(list(self.local.iterdir()), [])

    def test_only_real_window_can_complete(self):
        state = dict(
            ready=True,
            announced=True,
            requested_seconds=2,
            end_reason="window_closed",
            ended_utc="x",
            elapsed_seconds=2,
        )
        self.assertFalse(web.completed(state))
        state.update(
            requested_seconds=900, end_reason="timer_completed", elapsed_seconds=899
        )
        self.assertFalse(web.completed(state))
        state.update(elapsed_seconds=900)
        self.assertTrue(web.completed(state))
