"""Run in temporary storage. All fixtures are generated in memory."""

import io
import re
import sqlite3
import struct
import sys
import tempfile
import unittest
import wave
import zipfile
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import device
from PIL import Image
from werkzeug.datastructures import FileStorage


def office_file(ext, extra=None):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as z:
        if ext in ("docx", "xlsx", "pptx"):
            path, tag, suffix = {
                "docx": ("word/document.xml", "document", "wordprocessingml.document"),
                "xlsx": ("xl/workbook.xml", "workbook", "spreadsheetml.sheet"),
                "pptx": (
                    "ppt/presentation.xml",
                    "presentation",
                    "presentationml.presentation",
                ),
            }[ext]
            z.writestr(
                "[Content_Types].xml",
                f'<Types><Default Extension="bin" ContentType="application/vnd.openxmlformats-officedocument.presentationml.printerSettings"/><Override PartName="/{path}" ContentType="application/vnd.openxmlformats-officedocument.{suffix}.main+xml"/></Types>',
            )
            z.writestr("_rels/.rels", "<Relationships/>")
            z.writestr(path, f"<{tag}/>")
        else:
            z.writestr(
                "mimetype",
                "application/vnd.oasis.opendocument."
                + {"odt": "text", "ods": "spreadsheet", "odp": "presentation"}[ext],
            )
            z.writestr("META-INF/manifest.xml", "<manifest/>")
            z.writestr("content.xml", "<document-content/>")
        for key, body in (extra or {}).items():
            z.writestr(key, body)
    return stream.getvalue()


class Files(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.addClassCleanup(cls.rename_check)
        cls.db = Path(cls.temp.name) / "files.db"
        cls.app = device.make(cls.db)
        cls.addClassCleanup(cls.app.extensions["source_directory"].cleanup)
        cls.app.testing = True
        cls.mod = sys.modules["explorer_device_app"]
        cls.formats = sys.modules["explorer_device_app.formats"]
        cls.logic = sys.modules["explorer_device_app.explore"]
        cls.v = sys.modules["explorer_device_app.disk"].DiskVault(cls.db)
        cls.uid = cls.v.create_user("owner", "Owner", "a sufficiently long password")
        cls.rid = cls.v.create_user(
            "reader", "Reader", "another sufficiently long password"
        )
        cls.ids = [
            cls.v.upload(cls.uid, f"Report {n}.csv", b"x" * n, "text/csv")
            for n in range(1, 12)
        ]
        cls.a = cls.app.test_client()
        cls.b = cls.app.test_client()
        for client, user, pw in [
            (cls.a, "owner", "a sufficiently long password"),
            (cls.b, "reader", "another sufficiently long password"),
        ]:
            client.get("/login")
            with client.session_transaction() as session:
                token = session["csrf"]
            if (
                client.post(
                    "/login", data=dict(csrf=token, login=user, password=pw)
                ).status_code
                != 303
            ):
                raise AssertionError("Sign in")
            client.get("/")

    @classmethod
    def rename_check(cls):
        if cls.db.exists():
            moved = cls.db.with_suffix(".closed")
            cls.db.rename(moved)
            moved.rename(cls.db)

    def post(self, c, path, **data):
        with c.session_transaction() as session:
            data["csrf"] = session["csrf"]
        return c.post(path, data=data)

    def test_natural_and_byte_order_across_pages(self):
        for sort in ("size", "name"):
            for direction in ("asc", "desc"):
                got = []
                for page in (1, 2):
                    r = self.a.get(
                        f"/?q=Report&sort={sort}&order={direction}&scope=mine&kind=csv&page={page}"
                    )
                    self.assertEqual(r.status_code, 200)
                    got.extend(
                        int(i)
                        for i in re.findall(rb">Report (\d+)\.csv</strong>", r.data)
                    )
                    for text in [
                        b"scope=mine",
                        b"kind=csv",
                        b"q=Report",
                        b"sort=" + sort.encode(),
                    ]:
                        self.assertIn(text, r.data)
                self.assertEqual(got, sorted(range(1, 12), reverse=direction == "desc"))
        self.assertIn(b"Page 1 of 1", self.a.get("/?view=compact&q=Report").data)
        self.assertIn(b"66 B", self.a.get("/?q=Report").data)

    def test_time_and_size_windows(self):
        now = datetime.now(UTC)
        rows = [
            dict(
                doc_id=str(n),
                title=str(n),
                size=size,
                filename="note.pdf",
                owner_id="a",
                updated=(now - timedelta(days=n)).isoformat(),
            )
            for n, size in [(9, 100), (2, 1048576), (1, 5242881)]
        ]
        opts = dict(
            sort="updated", order="desc", size="all", kind="Documents", days="7"
        )

        def picked(**kw):
            return [
                d["doc_id"] for d in self.logic.ordered(rows, "a", {**opts, **kw}, now)
            ]

        self.assertEqual(picked(), ["1", "2"])
        self.assertEqual(picked(order="asc", days="all"), ["9", "2", "1"])
        self.assertEqual(picked(size="medium"), ["2"])
        self.assertEqual(picked(size="large"), ["1"])
        self.assertEqual(picked(kind="Images"), [])

    def test_invalid_controls(self):
        for name in ("sort", "order", "size", "kind", "days", "scope", "view"):
            self.assertEqual(self.a.get("/?" + name + "=invalid").status_code, 400)

    def test_archives_check_rights_and_version(self):
        d = self.ids[0]
        item = d + "-1"

        def pick(c, *choices):
            return self.post(c, "/download-selected", item=list(choices))

        self.assertEqual(pick(self.b, item).status_code, 404)
        self.v.share(self.uid, d, "reader")
        try:
            self.assertIn(b"Report 1.csv", self.b.get("/?kind=csv&scope=shared").data)
            result = pick(self.b, item)
            self.assertEqual(result.status_code, 200)
            with zipfile.ZipFile(io.BytesIO(result.data)) as z:
                self.assertEqual(z.read(z.namelist()[0]), b"x")
            self.assertEqual(pick(self.b, item, self.ids[1] + "-1").status_code, 404)
        finally:
            self.v.share(self.uid, d, "reader", revoke=True)
        self.assertEqual(pick(self.b, item).status_code, 404)
        self.assertEqual(pick(self.a, d + "-2").status_code, 409)
        self.assertEqual(pick(self.a, item, item).status_code, 400)
        self.assertEqual(pick(self.a, *[i + "-1" for i in self.ids]).status_code, 400)
        self.assertEqual(
            self.a.post("/download-selected", data={"item": item}).status_code, 403
        )
        self.assertEqual(pick(self.a, "bad-id").status_code, 400)
        self.assertNotIn(b"Report 1.csv", self.b.get("/").data)

    def test_zip_corrupt_data_and_total_limit(self):
        doc = self.v.upload(self.uid, "Checksum.txt", b"secret", "text/plain")
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute(
                "UPDATE versions SET size=? WHERE doc_id=?", (21 * 1024 * 1024, doc)
            )
        self.assertEqual(
            self.post(self.a, "/download-selected", item=doc + "-1").status_code, 413
        )
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute(
                "UPDATE versions SET size=6,sha256='wrong' WHERE doc_id=?", (doc,)
            )
        self.assertEqual(
            self.post(self.a, "/download-selected", item=doc + "-1").status_code, 502
        )

    def test_office_upload_download_and_duplicate_names(self):
        raw = office_file("docx")
        items = []
        for _ in range(2):
            r = self.post(self.a, "/upload", file=(io.BytesIO(raw), "Minutes.docx"))
            self.assertEqual(r.status_code, 303)
            items.append(r.location.rsplit("/", 1)[1] + "-1")
            self.assertEqual(self.a.get(r.location + "/download/1").data, raw)
        result = self.post(self.a, "/download-selected", item=items)
        with zipfile.ZipFile(io.BytesIO(result.data)) as z:
            self.assertEqual(len(set(z.namelist())), 2)
            self.assertTrue(all(z.read(name) == raw for name in z.namelist()))

    def test_office_print_settings(self):
        content = office_file(
            "pptx", {"ppt/printerSettings/printerSettings1.bin": b"printer properties"}
        )
        self.assertTrue(self.formats.office("pptx", content).endswith(".presentation"))
        with self.assertRaises(ValueError):
            self.formats.office(
                "pptx", office_file("pptx", {"ppt/unknown.bin": b"blocked"})
            )

    def test_all_types(self):
        examples = {
            x: office_file(x) for x in ("docx", "xlsx", "pptx", "odt", "ods", "odp")
        }
        for ext, kind in {
            "jpg": "JPEG",
            "jpeg": "JPEG",
            "png": "PNG",
            "webp": "WEBP",
            "bmp": "BMP",
            "gif": "GIF",
        }.items():
            image = io.BytesIO()
            Image.new("RGB", (8, 8)).save(image, format=kind)
            examples[ext] = image.getvalue()
        examples.update(
            txt=b"Notes",
            csv=b"title,size\nNotes,12",
            tsv=b"code\tname",
            md=b"# Topic",
            log=b"line",
            json=b'{"ok":true}',
            pdf=b"%PDF-1.7\n%%EOF",
        )
        sound = io.BytesIO()
        with wave.open(sound, "wb") as w:
            w.setparams((1, 1, 8000, 0, "NONE", ""))
            w.writeframes(bytes(100))
        examples["wav"] = sound.getvalue()

        def box(kind, data):
            return struct.pack(">I4s", 8 + len(data), kind) + data

        for kind in ("mp4", "m4a"):
            examples[kind] = (
                box(b"ftyp", b"isom0000")
                + box(b"moov", b"metadata")
                + box(b"mdat", b"contents")
            )
        self.assertEqual(set(examples), set(self.formats.EXTENSIONS))
        for ext, raw in examples.items():
            with self.subTest(extension=ext):
                name, content, mime = self.mod.validate(
                    FileStorage(io.BytesIO(raw), filename="Sample." + ext.upper())
                )
                self.assertEqual(content, raw)
                self.assertTrue(mime)

    def test_rejections(self):
        for ext, raw in [
            ("exe", b"MZ"),
            ("jpg", b"bad"),
            ("zip", office_file("docx")),
            ("docm", office_file("docx")),
            ("docx", office_file("xlsx")),
            ("xlsx", b"bad"),
            ("mp4", b"bad"),
            ("json", b"bad"),
            ("xls", b"bad"),
            ("csv", b"\x00"),
            ("docx", office_file("docx", {"word/vbaProject.bin": b"blocked"})),
            ("docx", office_file("docx", {"../outside.txt": b"blocked"})),
            ("csv", b"x" * 10485761),
        ]:
            with self.subTest(extension=ext), self.assertRaises(self.mod.Problem):
                self.mod.validate(FileStorage(io.BytesIO(raw), filename="test." + ext))

    def test_malaysia_midnight_and_year(self):
        local = sys.modules["explorer_device_app.library_view"].myt
        self.assertEqual(local("2026-12-29T16:34:00+00:00"), "30 Dec 2026 · 00:34")
        self.assertEqual(local("2026-12-31T16:00:00Z"), "01 Jan 2027 · 00:00")
        self.assertIn("Updated · MYT", self.a.get("/").get_data(as_text=True))

    def test_thumbnail_permission_and_revoke(self):
        buf = io.BytesIO()
        Image.new("RGB", (480, 240), "green").save(buf, "PNG")
        doc = self.v.upload(self.uid, "photo.png", buf.getvalue(), "image/png")
        link = f"/files/{doc}/1"
        self.assertIn((link + "/thumbnail").encode(), self.a.get("/?q=photo.png").data)
        self.assertEqual(self.b.get(link + "/thumbnail").status_code, 404)
        self.v.share(self.uid, doc, "reader")
        for suffix, width in [("preview", 480), ("thumbnail", 132)]:
            r = self.b.get(link + "/" + suffix)
            self.assertEqual(r.headers["Cache-Control"], "no-store")
            self.assertEqual(r.mimetype, "image/png")
            with Image.open(io.BytesIO(r.data)) as picture:
                self.assertEqual(picture.width, width)
        self.v.share(self.uid, doc, "reader", True)
        for suffix in ("preview", "thumbnail"):
            self.assertEqual(self.b.get(link + "/" + suffix).status_code, 404)
        self.assertEqual(self.post(self.b, link + "/verify").status_code, 404)
        self.assertEqual(self.post(self.a, link + "/verify").status_code, 303)

    def test_preview_types_and_headers(self):
        doc = self.v.upload(
            self.uid, "sheet.pdf", b"%PDF-1.5\n%%EOF", "application/pdf"
        )
        r = self.a.get(f"/files/{doc}/1/preview")
        self.assertEqual(r.mimetype, "application/pdf")
        self.assertEqual(r.headers["X-Frame-Options"], "SAMEORIGIN")
        self.assertIn(b"<iframe", self.a.get("/documents/" + doc).data)
        self.assertEqual(
            self.a.get("/documents/" + doc).headers["X-Frame-Options"], "DENY"
        )
        doc = self.v.upload(
            self.uid,
            "plan.docx",
            office_file("docx", {"word/custom.xml": "<a/>"}),
            "office",
        )
        self.assertIn(
            "No text excerpt", self.a.get(f"/files/{doc}/1/preview").json["text"]
        )
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(
                "word/document.xml", "<document><p>Review</p><p>notes</p></document>"
            )
        self.assertEqual(
            sys.modules["explorer_device_app.library_view"].excerpt(
                buf.getvalue(), "docx"
            ),
            "Review notes",
        )
        doc = self.v.upload(self.uid, "data.csv", b"year,2026", "text/csv")
        self.assertEqual(
            self.a.get(f"/files/{doc}/1/preview").json["text"], "year,2026"
        )

    def test_folders_batch_and_private_preferences(self):
        def action(**kw):
            return self.post(self.a, "/organise", **kw)

        self.assertEqual(
            self.a.post("/organise", data={"action": "new", "name": "no"}).status_code,
            403,
        )
        root = action(action="new", name="Cloud").location.split("folder=")[1]
        self.assertEqual(action(action="new", name="cloud").status_code, 409)
        child = action(action="new", folder=root, name="Evidence").location.split(
            "folder="
        )[1]
        self.assertEqual(action(action="remove", folder=root).status_code, 409)
        self.assertEqual(self.b.get("/?folder=" + child).status_code, 409)
        self.assertNotIn(b"Evidence", self.b.get("/").data)
        self.assertEqual(
            action(action="rename", folder=child, name="Results").status_code, 303
        )
        ds = []
        for name in ["First.csv", "Second.csv"]:
            res = self.post(
                self.a, "/batch-upload", folder=child, file=(io.BytesIO(b"ok,1"), name)
            )
            self.assertEqual(res.status_code, 201)
            self.assertTrue(res.json["placed"])
            ds.append(res.json["id"])
        self.assertEqual(
            self.post(
                self.a,
                "/batch-upload",
                folder=child,
                file=(io.BytesIO(b"bad"), "bad.exe"),
            ).status_code,
            400,
        )
        view = self.a.get("/?folder=" + child).data
        self.assertIn(b"First.csv", view)
        self.assertIn(b"Second.csv", view)
        self.assertIn(b"Results", view)

        # Other tests share the database. Equal timestamps can put a file on page 2.
        def in_root(doc, name):
            page = self.a.get("/?folder=root&q=" + name)
            self.assertEqual(page.status_code, 200)
            self.assertNotIn(b"Page 1 of 2", page.data)
            return (
                f'href="/documents/{doc}"'.encode() in page.data,
                f">{name}</strong>".encode() in page.data,
            )

        for doc, name in zip(ds, ("First.csv", "Second.csv")):
            self.assertEqual(in_root(doc, name), (False, False))
        for mark, scope in [("stars", "starred"), ("pins", "pinned")]:
            self.assertEqual(action(action=mark, doc=ds[0]).status_code, 303)
            self.assertIn(b"First.csv", self.a.get("/?scope=" + scope).data)
            self.assertNotIn(b"Second.csv", self.a.get("/?scope=" + scope).data)
        self.assertEqual(
            action(action="move", item=[d + "-1" for d in ds], folder=root).status_code,
            303,
        )
        self.assertIn(b"First.csv", self.a.get("/?folder=" + root).data)
        self.assertEqual(action(action="remove", folder=child).status_code, 303)
        self.assertEqual(action(action="remove", folder=root).status_code, 303)
        for doc, name in zip(ds, ("First.csv", "Second.csv")):
            self.assertEqual(in_root(doc, name), (True, True))
        disk = sys.modules["explorer_device_app.disk"].DiskVault(self.db)
        self.assertIn(ds[0], disk.preferences(self.uid)[1]["pins"])

    def test_bin_version_recovery_revokes_shares(self):
        d = self.v.upload(self.uid, "private.txt", b"first", "text/plain")
        self.v.upload(self.uid, "private.txt", b"second", "text/plain", d, 1)
        self.v.share(self.uid, d, "reader")
        self.assertNotIn(b"File activity", self.b.get("/documents/" + d).data)
        self.v.edit(self.uid, d, 2, delete=True)
        self.assertIn(b"private.txt", self.a.get("/bin").data)
        self.assertNotIn(b"private.txt", self.b.get("/bin").data)
        path = f"/bin/{d}/recover"
        self.assertEqual(self.post(self.b, path, rev=3).status_code, 404)
        self.assertEqual(self.post(self.a, path, rev=2).status_code, 409)
        self.assertEqual(self.post(self.a, path, rev=3).status_code, 303)
        self.assertIn(b"Recovered privately", self.a.get("/documents/" + d).data)
        for n, t in [(1, b"first"), (2, b"second")]:
            self.assertEqual(self.a.get(f"/documents/{d}/download/{n}").data, t)
            self.assertEqual(self.b.get(f"/files/{d}/{n}/preview").status_code, 404)
        self.assertNotIn(b"private.txt", self.a.get("/bin").data)

    def test_bin_corrupt_version_stays_removed(self):
        d = self.v.upload(self.uid, "damaged.txt", b"data", "text/plain")
        self.v.edit(self.uid, d, 1, delete=True)
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute("UPDATE versions SET content=? WHERE doc_id=?", (b"oops", d))
        self.assertEqual(self.post(self.a, f"/bin/{d}/recover", rev=2).status_code, 502)
        self.assertIn(b"damaged.txt", self.a.get("/bin").data)

    def test_exact_edge_fixture_and_rendered_preview(self):
        from types import SimpleNamespace
        from urllib.parse import parse_qs, urlparse

        import edge_check

        node = ""
        for name in ("Fixture", "Evidence"):
            res = self.post(self.a, "/organise", folder=node, name=name, action="new")
            self.assertEqual(res.status_code, 303)
            node = parse_qs(urlparse(res.location).query)["folder"][0]
        buf = io.BytesIO()
        Image.new("RGB", (240, 160), "#5742b7").save(buf, "PNG")
        files = [
            ("workspace-photo.png", buf.getvalue()),
            ("workspace-notes.txt", b"Cloud file check"),
        ]
        ids = []
        for file_name, data in files:
            res = self.post(
                self.a, "/batch-upload", folder=node, file=(io.BytesIO(data), file_name)
            )
            self.assertEqual(res.status_code, 201)
            self.assertTrue(res.json["placed"])
            ids.append(res.json["id"])
        listing = self.a.get("/?folder=" + node).get_data(as_text=True)
        self.assertEqual(listing.count('class="pair row"'), 2)
        doc = ids[0]
        path = "/documents/" + doc
        self.assertIn('href="' + path + '"', listing)
        detail = self.a.get(path).get_data(as_text=True)
        self.assertIn("<h1>workspace-photo.png</h1>", detail)
        self.assertIn('class="panel preview"', detail)
        report = {}
        for page, kind, size in [
            (listing, "thumbnail", (132, 88)),
            (detail, "preview", (240, 160)),
        ]:
            src = f"/files/{doc}/1/{kind}"
            self.assertIn('src="' + src + '"', page)
            response = self.a.get(src)
            edge_check.check_png(
                SimpleNamespace(status=response.status_code, headers=response.headers),
                report,
                kind,
            )
            with Image.open(io.BytesIO(response.data)) as im:
                im.load()
                self.assertEqual(im.size, size)
                self.assertEqual(im.convert("RGB").getpixel((0, 0)), (87, 66, 183))
            response.close()
            self.assertEqual(self.b.get(src).status_code, 404)
        for flag in ("stars", "pins"):
            self.assertEqual(
                self.post(self.a, "/organise", action=flag, doc=doc).status_code, 303
            )
        self.assertIn(b"workspace-photo.png", self.a.get("/?scope=starred").data)
        self.assertIn(b"workspace-photo.png", self.a.get("/?scope=pinned").data)

    def test_z_parallel_same_name_preserves_every_file(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor

        barrier = threading.Barrier(8, timeout=12)

        def create(n):
            barrier.wait()
            return self.v.upload(
                self.uid, "Team.csv", f"value,{n}".encode(), "text/csv"
            )

        with ThreadPoolExecutor(max_workers=8) as pool:
            ids = list(pool.map(create, range(8)))
        self.assertEqual(len(set(ids)), 8)
        expected = {"Team.csv"} | {f"Team ({n}).csv" for n in range(1, 8)}
        self.assertEqual({self.v.meta(self.uid, d)["title"] for d in ids}, expected)
        for n, d in enumerate(ids):
            self.assertEqual(
                self.a.get("/documents/" + d + "/download/1").data,
                f"value,{n}".encode(),
            )

    def test_z_folder_and_version_names(self):
        node = self.post(
            self.a, "/organise", action="new", name="Files 2026"
        ).location.split("folder=")[1]

        def send(file, folder):
            result = self.post(
                self.a, "/batch-upload", folder=folder, file=(io.BytesIO(b"x"), file)
            )
            self.assertEqual(result.status_code, 201)
            return result.json["id"]

        a = send("Costs.csv", "")
        b = send("Costs.csv", node)
        c = send("COSTS.CSV", node)
        self.assertEqual(self.v.meta(self.uid, a)["filename"], "Costs.csv")
        self.assertEqual(self.v.meta(self.uid, b)["filename"], "Costs.csv")
        self.assertEqual(self.v.meta(self.uid, c)["filename"], "COSTS (1).CSV")
        self.v.upload(self.uid, "Costs.csv", b"updated", "text/csv", b, 1)
        self.assertEqual(self.v.meta(self.uid, b)["title"], "Costs.csv")
        self.assertEqual(self.v.meta(self.uid, b)["current_version"], 2)
        other = self.v.upload(self.rid, "Costs.csv", b"independent", "text/csv")
        self.assertEqual(self.v.meta(self.rid, other)["title"], "Costs.csv")

    def test_z_unicode_long_name_legacy_and_suffix(self):
        naming = sys.modules["explorer_device_app.naming"]
        name = "中" * 48 + ".pdf"
        result = naming.available(name, {name})
        self.assertLessEqual(len(result.encode()), 150)
        self.assertTrue(result.endswith(" (1).pdf"))
        self.assertEqual(
            naming.available("test (1).pdf", {"test (1).pdf"}), "test (2).pdf"
        )
        self.assertEqual(
            naming.available("é.pdf", {naming.folded("e\u0301.pdf")}), "é (1).pdf"
        )
        d = self.v.upload(self.uid, "Legacy.txt", b"first", "text/plain")
        e = self.v.upload(self.uid, "Legacy.txt", b"second", "text/plain")
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE documents SET title='Legacy.txt' WHERE doc_id=?", (e,))
            conn.execute(
                "UPDATE versions SET filename='Legacy.txt' WHERE doc_id=?", (e,)
            )
        response = self.a.get("/?q=Legacy").data
        self.assertIn(b">Legacy (1).txt</strong>", response)
        self.assertIn(b">Legacy.txt</strong>", response)
        self.assertEqual(self.v.meta(self.uid, e)["filename"], "Legacy.txt")
        self.assertEqual(self.v.meta(self.uid, d)["filename"], "Legacy.txt")
        new = self.v.upload(self.uid, "Legacy.txt", b"third", "text/plain")
        self.assertEqual(self.v.meta(self.uid, new)["title"], "Legacy (2).txt")
