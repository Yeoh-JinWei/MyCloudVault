"""Check real Flask endpoints using two isolated user identities."""

import io
import sys
import tempfile
import unittest
from pathlib import Path

import device
import samples
from PIL import Image
from test_files import office_file
from werkzeug.datastructures import FileStorage


class Menu(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        db = Path(temp.name) / "vault.db"
        cls.app = device.make(db)
        cls.app.testing = True
        cls.addClassCleanup(cls.app.extensions["source_directory"].cleanup)
        cls.mod = sys.modules["explorer_device_app"]
        cls.v = sys.modules["explorer_device_app.disk"].DiskVault(db)
        cls.a, cls.b = cls.app.test_client(), cls.app.test_client()
        for c, name in [(cls.a, "author"), (cls.b, "reader")]:
            user = cls.v.create_user(name, name, "temporary local review")
            if c is cls.a:
                cls.uid = user
            c.get("/login")
            with c.session_transaction() as session:
                token = session["csrf"]
            if (
                c.post(
                    "/login",
                    data=dict(
                        csrf=token, login=name, password="temporary local review"
                    ),
                ).status_code
                != 303
            ):
                raise AssertionError("login")
            c.get("/")

    def post(self, c, path, **args):
        with c.session_transaction() as s:
            args["csrf"] = s["csrf"]
        return c.post(path, data=args)

    def put(self, name, raw):
        return self.v.upload(
            self.uid, *self.mod.validate(FileStorage(io.BytesIO(raw), filename=name))
        )

    def test_action_rights_and_personal_marks(self):
        d = self.put("marks.txt", b"review")
        self.v.share(self.uid, d, "reader")
        for c, flag in [(self.a, "1"), (self.b, "0")]:
            html = c.get("/?q=marks.txt").get_data(as_text=True)
            self.assertIn('data-own="' + flag + '"', html)
            self.assertIn('data-doc="' + d + '"', html)
            self.assertIn('aria-haspopup="menu"', html)
            self.assertIn('id="file-dialog"', html)
        for action, scope in [("stars", "starred"), ("pins", "pinned")]:
            r = self.post(self.b, "/organise", action=action, doc=d, from_menu="yes")
            self.assertEqual(r.json, dict(mark=action, enabled=True))
            self.assertIn(d.encode(), self.b.get("/?scope=" + scope).data)
            self.assertNotIn(d.encode(), self.a.get("/?scope=" + scope).data)
        for command in ("rename", "delete"):
            self.assertEqual(
                self.post(
                    self.b,
                    f"/documents/{d}/{command}",
                    rev=1,
                    confirm="yes",
                    title="bad",
                ).status_code,
                404,
            )
        self.v.share(self.uid, d, "reader", True)
        self.assertEqual(
            self.post(
                self.b, "/organise", action="stars", doc=d, from_menu="yes"
            ).status_code,
            404,
        )

    def test_confirmation_conflict_and_csrf(self):
        d = self.put("confirm.txt", b"sample")
        base = "/documents/" + d
        self.assertEqual(
            self.a.post(
                "/organise", data=dict(action="stars", doc=d, from_menu="yes")
            ).status_code,
            403,
        )
        self.assertEqual(self.post(self.a, base + "/delete", rev=1).status_code, 400)
        self.assertEqual(
            self.post(self.a, base + "/rename", title="New title", rev=1).status_code,
            303,
        )
        self.assertEqual(
            self.post(self.a, base + "/delete", rev=1, confirm="yes").status_code, 409
        )
        self.assertEqual(self.a.get(base).status_code, 200)
        self.assertEqual(
            self.post(self.a, base + "/delete", rev=2, confirm="yes").status_code, 303
        )
        self.assertIn(b"New title", self.a.get("/bin").data)

    def test_preview_samples_and_revocation(self):
        for name, data, kind in [
            ("sample.mp4", samples.CLIP, "video"),
            ("sample.pdf", samples.PAGE, "pdf"),
            ("sample.wav", samples.audio(), "audio"),
        ]:
            d = self.put(name, data)
            self.assertIn(
                'data-kind="' + kind + '"',
                self.a.get("/?q=" + name).get_data(as_text=True),
            )
            path = f"/files/{d}/1/preview"
            self.assertEqual(self.b.get(path).status_code, 404)
            self.v.share(self.uid, d, "reader")
            r = self.b.get(path)
            self.assertEqual(r.data, data)
            self.assertEqual(r.headers["Cache-Control"], "no-store")
            self.v.share(self.uid, d, "reader", True)
            self.assertEqual(self.b.get(path).status_code, 404)

    def test_office_covers_checked_and_scaled(self):
        buf = io.BytesIO()
        Image.new("RGB", (400, 200), "red").save(buf, "JPEG")
        d = self.put(
            "cover.docx",
            office_file("docx", {"docProps/thumbnail.jpeg": buf.getvalue()}),
        )
        url = f"/files/{d}/1/thumbnail"
        self.assertEqual(self.b.get(url).status_code, 404)
        self.v.share(self.uid, d, "reader")
        r = self.b.get(url)
        self.assertEqual(r.mimetype, "image/png")
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        with Image.open(io.BytesIO(r.data)) as img:
            self.assertEqual(img.size, (144, 72))
        self.v.share(self.uid, d, "reader", True)
        self.assertEqual(self.b.get(url).status_code, 404)

    def test_bad_cover_falls_back_to_text(self):
        doc = office_file("docx", {"docProps/thumbnail.jpeg": b"not an image"})
        d = self.put("fallback.docx", doc)
        self.assertEqual(self.a.get(f"/files/{d}/1/thumbnail").json, dict(text=""))

    def test_static_files_and_policy(self):
        for name in (
            "pdfjs.js",
            "pdfworker.js",
            "menu.js",
            "tiles.js",
            "PDFJS_LICENSE.md",
        ):
            with self.a.get("/static/" + name) as res:
                self.assertEqual(res.status_code, 200)
                if name.endswith(".js"):
                    self.assertIn("javascript", res.mimetype)
        csp = self.a.get("/").headers["Content-Security-Policy"]
        self.assertIn("media-src 'self' blob:", csp)
        self.assertNotIn("unsafe-", csp)

    def folder(self, name):
        r = self.post(self.a, "/organise", action="new", name=name)
        self.assertEqual(r.status_code, 303)
        return r.location.split("folder=")[1]

    def test_multiselect_same_folder_and_back(self):
        folder = self.folder("Travel")
        ids = [
            self.put(n + ".txt", n.encode()) for n in ("ticket", "stay", "checklist")
        ]
        data = [doc + "-1" for doc in ids[:2]]
        self.assertEqual(
            self.post(
                self.a, "/organise", action="move", item=data, folder=folder
            ).status_code,
            303,
        )
        page = self.a.get("/?folder=" + folder).data
        for doc in ids[:2]:
            self.assertIn(doc.encode(), page)
        self.assertNotIn(ids[2].encode(), page)
        self.assertEqual(
            self.post(
                self.a, "/organise", action="move", item=data, folder=""
            ).status_code,
            303,
        )
        for doc in ids[:2]:
            self.assertNotIn(doc.encode(), self.a.get("/?folder=" + folder).data)

    def test_reject_mixed_missing_duplicate_and_stale(self):
        folder = self.folder("No partial changes")
        x = self.put("first.txt", b"ok")
        y = self.put("second.txt", b"ok")
        for values, code in [
            ({"doc": x, "item": [x + "-1", y + "-1"]}, 400),
            ({"item": [x + "-1", x + "-1"]}, 400),
            ({"item": [x + "-1", y + "-9"]}, 409),
            ({"item": [x + "-1", "0" * 32 + "-1"]}, 404),
            ({"item": []}, 400),
            ({"item": [x + "-1", y + "-x"]}, 400),
        ]:
            before = self.v.preferences(self.uid)
            self.assertEqual(
                self.post(
                    self.a, "/organise", action="move", folder=folder, **values
                ).status_code,
                code,
            )
            self.assertEqual(self.v.preferences(self.uid), before)

    def test_multi_marks_use_explicit_intent(self):
        ids = [self.put("marks" + str(i) + ".txt", b"abc") for i in range(2)]
        for action in ("pins", "stars"):
            for intent in ("add", "add", "remove"):
                res = self.post(
                    self.a,
                    "/organise",
                    action=action,
                    intent=intent,
                    from_menu="yes",
                    item=[d + "-1" for d in ids],
                )
                self.assertEqual(res.json["enabled"], intent == "add")
                for d in ids:
                    self.assertEqual(
                        d in self.v.preferences(self.uid)[1][action], intent == "add"
                    )

    def test_revoke_one_before_batch(self):
        x = self.put("can-read.txt", b"one")
        y = self.put("revoked.txt", b"two")
        for doc in (x, y):
            self.v.share(self.uid, doc, "reader")
        self.v.share(self.uid, y, "reader", True)
        res = self.post(
            self.b,
            "/organise",
            action="stars",
            item=[x + "-1", y + "-1"],
            intent="add",
            from_menu="yes",
        )
        self.assertEqual(res.status_code, 404)
        self.assertNotIn(b"can-read.txt", self.b.get("/?scope=starred").data)

    def test_highlight_grid_and_loading(self):
        folder = self.folder("Project")
        self.put("view-test.txt", b"visible")
        for query, key in [("", "all"), ("root", "root"), (folder, folder)]:
            html = self.a.get("/?view=grid&folder=" + query).get_data(as_text=True)
            self.assertEqual(html.count('aria-current="location"'), 1)
            crumb = html.split('class="crumb"')[1].split("</div>")[0]
            current = next(
                line for line in crumb.splitlines() if 'aria-current="location"' in line
            )
            self.assertIn(
                ('data-location="' if key != folder else 'data-drop="') + key + '"',
                current,
            )
            self.assertIn('class="upload-meter" hidden', html)
            self.assertIn('class="panel list grid"', html)

    def test_select_compact_page_limit(self):
        ids = [self.put(f"group-row-{i}.txt", b"ab") for i in range(17)]
        values = [d + "-1" for d in ids]
        folder = self.folder("Page limit")
        self.assertEqual(
            self.post(
                self.a, "/organise", action="move", folder=folder, item=values
            ).status_code,
            400,
        )
        self.assertEqual(
            self.post(
                self.a, "/organise", action="move", folder=folder, item=values[:16]
            ).status_code,
            303,
        )
        self.assertEqual(
            self.a.get("/?view=compact&folder=" + folder).data.count(b'data-doc="'), 16
        )

    def test_storage_display_current_owned_bytes_only(self):
        def active():
            return sum(
                int(m["size"]) for m in self.v.owned(self.uid) if not m["deleted"]
            )

        def verify(total):
            label = self.app.jinja_env.filters["file_size"](total)
            result = self.a.get("/?scope=starred&q=unmatched").get_data(as_text=True)
            self.assertIn(f"<h2>My storage</h2>\n<strong>{label}</strong>", result)

        before = active()
        old = self.put("storage-check.txt", b"a" * 32768)
        verify(before + 32768)
        self.v.upload(self.uid, "storage-check.txt", b"b" * 65536, "text/plain", old, 1)
        verify(before + 65536)
        self.v.edit(self.uid, old, 2, delete=True)
        verify(before)
        self.assertEqual(
            self.post(self.a, "/bin/" + old + "/recover", rev=3).status_code, 303
        )
        verify(before + 65536)
