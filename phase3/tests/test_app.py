"""Synthetic data. No student profile or external network required."""

import hashlib
import io
import secrets
import time
import unittest
from unittest.mock import patch

from PIL import Image

from app import LIMIT, create_app
from app.local import demo
from app.store import enc, key, version


class Flows(unittest.TestCase):
    def setUp(self):
        ctx = demo()
        self.v, self.p = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.secret = secrets.token_hex(32)
        self.app = create_app(self.v, self.secret, local=True, node="one")
        self.app.testing = True
        self.a = self.app.test_client()
        self.b = self.app.test_client()
        self.uid = self.v.lookup("alex")["user_id"]
        self.login(self.a, "alex")

    def post(self, c, path, **values):
        with c.session_transaction() as sess:
            values["csrf"] = sess["csrf"]
        return c.post(path, data=values)

    def login(self, c, user):
        c.get("/login")
        self.assertEqual(
            self.post(c, "/login", login=user, password=self.p[user]).status_code, 303
        )
        self.assertEqual(c.get("/").status_code, 200)

    def put(self, data=b"one", name="note.txt", **kw):
        return self.post(self.a, "/upload", file=(io.BytesIO(data), name), **kw)

    def doc(self):
        r = self.put()
        self.assertEqual(r.status_code, 303)
        return r.location, r.location.split("/")[-1]

    def test_two_sessions_and_permissions(self):
        path, d = self.doc()
        self.login(self.b, "sam")
        url = path + "/download/1"
        self.assertEqual(self.b.get(url).status_code, 404)
        self.assertEqual(
            self.post(self.a, path + "/share", recipient="SAM").status_code, 303
        )
        self.assertIn(b"note.txt", self.b.get("/?scope=shared").data)
        got = self.b.get(url)
        self.assertEqual(got.data, b"one")
        self.assertEqual(
            got.headers["X-Checksum-SHA256"], hashlib.sha256(got.data).hexdigest()
        )
        self.assertIn("attachment", got.headers["Content-Disposition"])
        for action, fields in [
            ("rename", {"title": "New"}),
            ("delete", {"confirm": "yes"}),
            ("share", {"recipient": "alex"}),
            ("restore", {"number": "1"}),
            ("revoke", {"recipient": "sam"}),
        ]:
            self.assertEqual(
                self.post(self.b, path + "/" + action, rev=1, **fields).status_code, 404
            )
        self.assertEqual(
            self.post(
                self.b, "/upload", doc=d, rev=1, file=(io.BytesIO(b"bad"), "bad.txt")
            ).status_code,
            404,
        )
        self.assertEqual(
            self.post(self.a, path + "/revoke", recipient="sam").status_code, 303
        )
        self.assertEqual(self.b.get(url).status_code, 404)
        self.assertNotIn(b"note.txt", self.b.get("/").data)
        self.assertEqual(
            self.post(self.a, path + "/share", recipient="sam").status_code, 303
        )
        self.assertEqual(
            self.post(self.a, path + "/delete", rev=1, confirm="yes").status_code, 303
        )
        for c in [self.a, self.b]:
            self.assertEqual(c.get(url).status_code, 404)
            self.assertNotIn(b"note.txt", c.get("/").data)
        self.assertTrue(self.v.get(self.v.d, key(d, version(1))))

    def test_restore_then_new_version(self):
        path, d = self.doc()
        self.assertEqual(self.put(b"two", doc=d, rev=1).status_code, 303)
        self.assertEqual(
            self.post(self.a, path + "/restore", rev=2, number=1).status_code, 303
        )
        m = self.v.meta(self.uid, d)
        self.assertEqual((m["current_version"], m["latest_version"]), (1, 2))
        self.assertEqual(self.put(b"three", doc=d, rev=3).status_code, 303)
        for n, x in enumerate([b"one", b"two", b"three"], 1):
            self.assertEqual(self.a.get(path + "/download/" + str(n)).data, x)
        self.assertEqual(
            self.post(self.a, path + "/rename", rev=3, title="Stale").status_code, 409
        )
        self.assertEqual(self.put(b"stale", doc=d, rev=3).status_code, 409)

    def test_interleaved_writers(self):
        path, d = self.doc()
        v = self.v
        original = v.stage

        def stage(*args):
            vid = original(*args)
            v.edit(self.uid, d, 1, title="First writer")
            return vid

        with patch.object(v, "stage", side_effect=stage):
            self.assertEqual(self.put(b"second", doc=d, rev=1).status_code, 409)
        self.assertEqual(v.meta(self.uid, d)["title"], "First writer")
        self.assertIsNone(v.get(v.d, key(d, version(2))))
        self.assertEqual(self.a.get(path + "/download/1").data, b"one")

    def test_checksum_prevents_restore(self):
        path, d = self.doc()
        self.put(b"two", doc=d, rev=1)
        self.v.db.update_item(
            TableName=self.v.d,
            Key=enc(key(d, version(1))),
            UpdateExpression="SET sha256=:bad",
            ExpressionAttributeValues=enc({":bad": "0" * 64}),
        )
        self.assertEqual(
            self.post(self.a, path + "/restore", rev=2, number=1).status_code, 502
        )
        self.assertEqual(self.v.meta(self.uid, d)["current_version"], 2)

    def test_login_logout_csrf(self):
        self.assertEqual(self.a.post("/logout").status_code, 403)
        self.assertEqual(self.a.post("/logout", data={"csrf": "ç"}).status_code, 403)
        self.assertEqual(self.post(self.a, "/logout").status_code, 303)
        self.assertEqual(self.a.get("/diagnostics").status_code, 401)
        self.a.get("/login")
        self.assertEqual(
            self.post(self.a, "/login", login="alex", password="incorrect").status_code,
            401,
        )
        self.assertEqual(
            self.a.get("/", headers={"Host": "other.example"}).status_code, 400
        )

    def test_cookie_on_second_app_and_expiry(self):
        c = create_app(self.v, self.secret, local=True, node="two").test_client()
        c.set_cookie("cv-local", self.a.get_cookie("cv-local").value)
        self.assertEqual(c.get("/diagnostics").json, {"node": "two"})
        with c.session_transaction() as s:
            s["issued"] = int(time.time()) - 1800
        self.assertEqual(c.get("/diagnostics").status_code, 401)
        self.v.db.update_item(
            TableName=self.v.u,
            Key=enc({"user_id": self.uid}),
            UpdateExpression="SET enabled=:off",
            ExpressionAttributeValues=enc({":off": False}),
        )
        self.assertEqual(self.a.get("/diagnostics").status_code, 401)

    def test_production_headers(self):
        c = create_app(self.v, self.secret).test_client()
        base = "http://app.mycloudvault.tech"
        self.assertEqual(c.get("/login", base_url=base).status_code, 400)
        r = c.get("/login", base_url=base, headers={"X-Forwarded-Proto": "https"})
        for x in ["Secure", "HttpOnly", "SameSite=Lax", "__Host-cloudvault"]:
            self.assertIn(x, r.headers["Set-Cookie"])
        for x in [
            "Strict-Transport-Security",
            "Content-Security-Policy",
            "X-Request-ID",
        ]:
            self.assertIn(x, r.headers)
        self.assertEqual(
            c.get("/health", base_url="http://10.42.1.10").status_code, 200
        )

    def test_shared_attempt_limit(self):
        uid = self.v.lookup("sam")["user_id"]
        with patch("app.store.time.time", return_value=int(time.time()) + 120) as t:
            self.assertEqual(
                [self.v.reserve_login(uid) for i in range(7)], [True] * 6 + [False]
            )
            t.return_value += 60
            self.assertTrue(self.v.reserve_login(uid))
        self.assertTrue(self.v.user(uid)["enabled"])

    def test_unknown_name_limit(self):
        self.b.get("/login")
        with (
            patch("app.check_password_hash", return_value=False),
            patch("app.time.time", return_value=time.time() + 120),
        ):
            for _ in range(30):
                self.assertEqual(
                    self.post(
                        self.b, "/login", login="nobody", password="abc"
                    ).status_code,
                    401,
                )
            self.assertEqual(
                self.post(self.b, "/login", login="nobody", password="abc").status_code,
                429,
            )

    def test_search_and_pagination(self):
        self.v.page_size = 1
        for i in range(9):
            self.v.upload(self.uid, f"file-{i}.txt", b"z", "text/plain")
        self.assertEqual(
            self.a.get("/?scope=mine&page=2").data.count(b'class="line row"'), 1
        )
        self.assertIn(b"file-8.txt", self.a.get("/?q=FILE-8").data)
        self.assertNotIn(b"file-8.txt", self.a.get("/?scope=shared").data)
        path, _d = self.doc()
        self.post(self.a, path + "/rename", rev=1, title="Café <b>Test</b>")
        self.assertIn(b"&lt;b&gt;", self.a.get("/?q=cafe%CC%81").data)

    def test_size_boundary(self):
        r = self.put(b"x" * LIMIT)
        self.assertEqual(r.status_code, 303)
        self.assertEqual(len(self.a.get(r.location + "/download/1").data), LIMIT)
        self.assertEqual(self.put(b"x" * (LIMIT + 1)).status_code, 413)
        self.assertEqual(self.put(b"x" * (LIMIT + 200000)).status_code, 413)

    def test_bad_content(self):
        for n, x in [
            ("../x.txt", b"a"),
            ("x.txt", b""),
            ("a.txt", b"<script>"),
            ("a.exe", b"x"),
            ("x.png", b"abc"),
            ("x.pdf", b"abc"),
            ("a.pdf", b"%PDF-1.7 /JS %%EOF"),
            ("a.txt", b"\0"),
        ]:
            self.assertEqual(self.put(x, n).status_code, 400, n)

    def test_images_and_pdf(self):
        for ext in ["JPEG", "PNG", "PDF"]:
            data = io.BytesIO()
            Image.new("RGB", (8, 8), "navy").save(data, format=ext)
            self.assertEqual(
                self.put(data.getvalue(), "sample." + ext.lower()).status_code, 303
            )

    def test_lost_responses(self):
        def lost(fn):
            def call(**kwargs):
                fn(**kwargs)
                raise TimeoutError()

            return call

        with (
            patch.object(
                self.v.s3, "put_object", side_effect=lost(self.v.s3.put_object)
            ),
            patch.object(
                self.v.db,
                "transact_write_items",
                side_effect=lost(self.v.db.transact_write_items),
            ),
        ):
            path, _d = self.doc()
        self.assertEqual(self.a.get(path + "/download/1").data, b"one")
        self.assertEqual(len(self.v.listing(self.uid, "mine", "")), 1)

    def test_uncertain_commit(self):
        with patch.object(
            self.v.db, "transact_write_items", side_effect=TimeoutError()
        ) as fn:
            self.assertEqual(self.put().status_code, 503)
            self.assertEqual(fn.call_count, 2)
            self.assertEqual(fn.call_args_list[0], fn.call_args_list[1])
        self.assertFalse(self.v.listing(self.uid, "mine", ""))

    def test_missing_object_and_dependency(self):
        path, _d = self.doc()
        self.assertEqual(self.a.get("/dependencies").status_code, 200)
        with patch.object(
            self.v.s3, "get_object", side_effect=TimeoutError("sensitive detail")
        ):
            self.assertEqual(self.a.get("/dependencies").status_code, 503)
            response = self.a.get(path + "/download/1")
            self.assertEqual(response.status_code, 503)
            self.assertNotIn(b"sensitive detail", response.data)
            self.assertEqual(self.a.get("/health").status_code, 200)
        with patch.object(self.v.db, "get_item", side_effect=TimeoutError()):
            self.assertEqual(self.a.get("/dependencies").status_code, 503)
            self.assertEqual(self.a.get("/health").status_code, 200)
