"""Regression checks for the preview probe and its local-only report."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import edge_check as edge


class Probe(unittest.TestCase):
    def test_wrong_image_dimensions_fail(self):
        img = Mock()
        img.get_attribute.return_value = "/photo"
        expected = Mock()
        props = {"complete": True, "naturalWidth": 240, "naturalHeight": 160}

        def verify(name, value, timeout):
            self.assertEqual(value, props[name])

        expected.return_value.to_have_js_property.side_effect = verify
        edge.image_ready(img, (240, 160), "/photo", expected)
        self.assertEqual(expected.return_value.to_have_js_property.call_count, 3)
        with self.assertRaises(AssertionError):
            edge.image_ready(img, (132, 88), "/photo", expected)
        with self.assertRaises(edge.web.Stop):
            edge.image_ready(img, (240, 160), "/other", expected)

    def test_status_and_content_type(self):
        for status, mime in [(404, "image/png"), (200, "text/html")]:
            report = {}
            res = Mock(status=status, headers={"content-type": mime})
            with self.assertRaises(edge.web.Stop):
                edge.check_png(res, report, "preview")
            self.assertEqual(report["images"]["preview"]["http"], status)

    def test_local_failure_is_recorded_and_redacted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "workspace-edge-check.json"
            write = edge.save_result

            def fail(report, secrets):
                report["stage"] = "Check full preview pixels"
                secrets["alex"] = "sensitive-value"
                raise RuntimeError(
                    "Decode error sensitive-value http://127.0.0.1:3456/path\nCall log: hidden"
                )

            with (
                patch.object(edge, "run", side_effect=fail),
                patch.object(edge, "save_result", side_effect=lambda r: write(r, path)),
                contextlib.redirect_stdout(io.StringIO()) as text,
            ):
                self.assertEqual(edge.main(), 1)
            output = path.read_text(encoding="utf-8")
            logged = json.loads(output)
            self.assertEqual(logged["stage"], "Check full preview pixels")
            self.assertEqual(logged["status"], "EDGE_LOCAL_FAILED")
            self.assertIn("Decode error", logged["error"]["message"])
            for value in ("sensitive-value", "3456", "Call log"):
                self.assertNotIn(value, output + text.getvalue())
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_menu_command_once_and_intent_required(self):
        page, row = Mock(), Mock()
        trigger = row.locator.return_value
        trigger.get_attribute.return_value = "true"
        item = page.locator.return_value.locator.return_value
        item.get_attribute.return_value = "add"
        with contextlib.redirect_stdout(io.StringIO()):
            edge.menu_action(page, {}, row, "pins", "add")
            item.click.assert_called_once_with()
            report = {}
            with self.assertRaises(edge.web.Stop):
                edge.menu_action(page, report, row, "pins", "remove")
        item.click.assert_called_once_with()
        self.assertEqual(report["menu_probe"]["command"], "pins")

    def test_menu_timeout_logs_only_safe_flags_and_never_replays(self):
        page, row = Mock(), Mock()
        trigger = row.locator.return_value
        trigger.get_attribute.return_value = "true"
        menu = page.locator.return_value
        menu.is_visible.return_value = False
        item = menu.locator.return_value
        item.get_attribute.return_value = "add"
        item.is_visible.return_value = False
        item.click.side_effect = TimeoutError("private-sentinel")
        report = {}
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(TimeoutError):
            edge.menu_action(page, report, row, "stars", "add")
        self.assertEqual(item.click.call_count, 1)
        self.assertNotIn("private-sentinel", json.dumps(report))
        self.assertFalse(report["menu_probe"]["visible"])
        self.assertEqual(report["stage"], "File menu · stars · add · click")
