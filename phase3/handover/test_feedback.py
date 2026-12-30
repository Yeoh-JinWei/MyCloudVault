"""Feedback for browser and fallback routes using the packaged Flask application."""

import io
import secrets
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import device

MIB = 1024**2
INLINE = {"X-Vault-Feedback": "1"}


class Feedback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        db = Path(tmp.name) / "feedback.db"
        cls.app = device.make(db)
        cls.addClassCleanup(cls.app.extensions["source_directory"].cleanup)
        cls.Vault = sys.modules["explorer_device_app.disk"].DiskVault
        cls.v = cls.Vault(db)
        cls.uid = cls.v.create_user("testowner", "Owner", secrets.token_hex(20))

    def setUp(self):
        import time

        self.c = self.app.test_client()
        self.token = secrets.token_hex(16)
        with self.c.session_transaction() as s:
            s.update(uid=self.uid, issued=int(time.time()), csrf=self.token)

    def upload(self, body=b"ok", name="test.txt", path="/upload", inline=True, **kw):
        data = {"csrf": self.token, "file": (io.BytesIO(body), name), **kw}
        result = self.c.post(path, data=data, headers=INLINE if inline else {})
        result.request.environ["wsgi.input"].close()
        return result

    def test_early_413_before_identity_and_session_preserved(self):
        before = len(self.v.owned(self.uid))
        for inline in (True, False):
            r = self.upload(b"A" * (11 * MIB), inline=inline)
            self.assertEqual(r.status_code, 413)
            self.assertIn(b"10 MiB", r.data)
            self.assertNotIn(b"Sign in", r.data)
            if inline:
                self.assertEqual(r.json["reference"], r.headers["X-Request-ID"])
            else:
                self.assertIn(b"Back to documents", r.data)
            self.assertEqual(self.c.get("/").status_code, 200)
        self.assertEqual(len(self.v.owned(self.uid)), before)
        self.assertEqual(self.upload().status_code, 201)

    def test_exact_mib_and_one_byte_over(self):
        for path in ["/upload", "/batch-upload"]:
            bad = self.upload(b"x" * (10 * MIB + 1), path=path)
            self.assertEqual(bad.status_code, 413)
            self.assertIn("10 MiB", bad.json["message"])
            ok = self.upload(b"x" * (10 * MIB), path=path)
            self.assertEqual(ok.status_code, 201)
            self.assertTrue(ok.json["placed"])
            self.assertEqual(self.v.meta(self.uid, ok.json["id"])["size"], 10 * MIB)

    def test_json_limits(self):
        raw = b"{}" + b" " * (2 * MIB - 2)
        self.assertEqual(self.upload(raw, "notes.json").status_code, 201)
        bad = self.upload(raw + b" ", "notes.json")
        self.assertEqual(bad.status_code, 413)
        self.assertIn("2 MiB", bad.json["message"])

    def test_bad_content_has_specific_help(self):
        for name, body, hint in [
            ("test.txt", b"", "non-empty"),
            ("blank.pdf", b"bad", "PDF"),
            ("bad.png", b"bad", "pixels"),
            ("bad.json", b"{", "UTF-8"),
            ("bad.wav", b"x", "WAV"),
            ("bad.docx", b"bad", "macros"),
            ("test.exe", b"bad", "supported"),
            ("a" * 152 + ".txt", b"bad", "150"),
        ]:
            with self.subTest(name=name):
                r = self.upload(body, name)
                self.assertEqual(r.status_code, 400)
                self.assertIn(hint, r.json["message"])

    def test_stale_version_and_folder_do_not_write(self):
        d = self.upload().json["id"]
        self.assertEqual(self.upload(doc=d, rev=9).status_code, 409)
        self.assertEqual(self.v.meta(self.uid, d)["current_version"], 1)
        self.assertEqual(
            self.upload(path="/batch-upload", folder="0" * 24).status_code, 409
        )
        r = self.upload(b"new", doc=d, rev=1)
        self.assertEqual(r.json["id"], d)
        self.assertEqual(self.v.meta(self.uid, d)["current_version"], 2)

    def test_expiry_and_invalid_form_differ(self):
        self.assertEqual(self.upload(csrf="wrong").status_code, 403)
        with self.c.session_transaction() as s:
            s["issued"] = 1
        r = self.upload()
        self.assertEqual(r.status_code, 401)
        self.assertIn("Sign in", r.json["heading"])

    def test_error_destinations_and_safe_disclosure(self):
        log = patch.object(self.app.logger, "error")
        log.start()
        self.addCleanup(log.stop)
        doc = self.upload().json["id"]
        for url, fields, back in [
            (f"/documents/{doc}/share", dict(recipient="unknown"), "/documents/" + doc),
            ("/download-selected", {}, "/"),
            ("/bin/" + "1" * 32 + "/recover", dict(rev=1), "/bin"),
        ]:
            r = self.c.post(url, data={"csrf": self.token, **fields})
            self.assertIn(r.status_code, [400, 404])
            self.assertIn(f'href="{back}"'.encode(), r.data)
        self.assertIn(b"Clear filters", self.c.get("/?sort=no").data)
        with patch.object(
            self.Vault, "upload", side_effect=RuntimeError("internal sentinel")
        ):
            r = self.upload()
            self.assertIn(r.status_code, [500, 503])
            self.assertIn("already", r.json["message"])
            self.assertNotIn(b"sentinel", r.data)
        with patch.object(
            self.Vault, "preferences", side_effect=RuntimeError("internal sentinel")
        ):
            r = self.c.get("/documents/" + doc)
            self.assertIn(r.status_code, [500, 503])
            self.assertNotIn(b"sentinel", r.data)

    def test_zip_size_error_not_upload(self):
        ids = [self.upload(b"a" * (7 * MIB)).json["id"] for _ in range(3)]
        r = self.c.post(
            "/download-selected",
            data={"csrf": self.token, "item": [i + "-1" for i in ids]},
        )
        self.assertEqual(r.status_code, 413)
        self.assertIn(b"20 MiB", r.data)
        self.assertNotIn(b"10 MiB", r.data)
