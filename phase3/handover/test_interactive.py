import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import device
import web


class Access(unittest.TestCase):
    def test_local_existing_workspace_and_limit(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "test.sqlite3"
            a = device.make(db)
            self.addCleanup(a.extensions["source_directory"].cleanup)
            c = a.test_client()

            def send(user):
                res = c.get("/join")
                self.assertNotIn(b"invitation", res.data.lower())
                token = re.search(rb'name="csrf" value="([^"]+)"', res.data)[1].decode()
                return c.post(
                    "/join",
                    data=dict(
                        csrf=token,
                        name="Tester",
                        login=user,
                        password="fresh sample password",
                        repeat="fresh sample password",
                    ),
                )

            self.assertEqual(send("device1").status_code, 303)
            second = device.make(db)
            self.addCleanup(second.extensions["source_directory"].cleanup)
            c = second.test_client()
            self.assertEqual(send("device1").status_code, 409)
            self.assertEqual(send("device2").status_code, 303)
            self.assertEqual(send("device3").status_code, 409)
            self.assertNotIn(b"Create account", c.get("/login").data)

    def test_fallback_does_not_claim_registration(self):
        report = {}
        one, two = Mock(), Mock()
        with (
            patch.object(web, "page", side_effect=[one, two]),
            patch.object(web, "register", side_effect=web.Stop("Unavailable")),
            patch.object(web, "sign_in") as login,
        ):
            self.assertIs(
                web.prepare(Mock(), {"alex": "test"}, Mock(), report, Mock(), Mock()),
                two,
            )
        login.assert_called_once_with(two, "alex", "test")
        self.assertNotIn("registration", report)
        self.assertIn("registration_failure", report)

    def simulate(self, close_after=None):
        b, j = Mock(), Mock()
        b.is_connected.return_value = True
        j.context.pages = [j]
        t = [0]

        def wait(ms):
            t[0] += ms / 1000
            if close_after is not None and t[0] >= close_after:
                j.context.pages = []

        j.wait_for_timeout.side_effect = wait
        report = {}
        with patch.object(web.time, "monotonic", side_effect=lambda: t[0]):
            web.interact(b, j, report, Mock(), Mock(), web.time.time())
        return report["interactive"]

    def test_full_duration(self):
        status = self.simulate()
        self.assertEqual(status["elapsed_seconds"], 900)
        self.assertEqual(status["end_reason"], "timer_completed")

    def test_previous_early_exit_is_distinct(self):
        status = self.simulate(267)
        self.assertEqual(status["elapsed_seconds"], 267)
        self.assertEqual(status["end_reason"], "window_closed")

    def test_no_silent_time_reduction(self):
        with self.assertRaises(web.Stop):
            web.interact(Mock(), Mock(), {}, Mock(), Mock(), web.time.time() - 28 * 60)

    def test_window_size_is_not_fixed_during_registration(self):
        b = Mock()
        web.page(b, None)
        b.new_context.assert_called_once_with(no_viewport=True, service_workers="block")
        p = Mock()
        p.viewport_size = None
        p.evaluate.return_value = dict(
            width=1366, outer=1920, overflow=0, offset=0, headerGap=0
        )
        with self.assertRaises(web.Stop):
            web.layout(p, native=True)
        p.evaluate.return_value["width"] = 1912
        self.assertEqual(web.layout(p, native=True)["width"], 1912)
        p.evaluate.return_value["offset"] = 51
        with self.assertRaises(web.Stop):
            web.layout(p, native=True)

    def test_browser_reports_server_and_script_errors_without_urls(self):
        p = Mock()
        report = {}
        web.watch_errors(p, report)
        handlers = {call.args[0]: call.args[1] for call in p.on.call_args_list}
        for code in (200, 303, 404):
            handlers["response"](Mock(status=code, url=web.ORIGIN + "/secret"))
        web.verify_browser(report)
        handlers["response"](Mock(status=502, url=web.ORIGIN + "/secret"))
        handlers["pageerror"](RuntimeError("private"))
        self.assertEqual(
            report["browser_errors"], {"script": 1, "http_5xx": {"502": 1}}
        )
        with self.assertRaises(web.Stop):
            web.verify_browser(report)
