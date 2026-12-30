import io
import secrets
import tempfile
import unittest
from pathlib import Path

from app import create_app
from app.disk import DiskVault
from app.store import Problem
from run_local import local_workspace


class Workspace(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "workspace.sqlite3"
        self.v = DiskVault(self.path)
        self.pw = secrets.token_urlsafe(20)

    def pair(self):
        a = self.v.create_user("alex", "Alex Tan", self.pw)
        b = self.v.create_user("sam", "Sam Lee", secrets.token_urlsafe(20))
        d = self.v.upload(a, "Plan.txt", b"one", "text/plain")
        return a, b, d

    def test_names_and_host_boundary(self):
        app, _ = local_workspace(self.path)
        c = app.test_client()
        for host in ("mycloudvault.localhost", "localhost", "127.0.0.1"):
            r = c.get("/login", base_url="http://" + host + ":5050")
            self.assertEqual(r.status_code, 200)
            self.assertIn(b"MyCloudVault", r.data)
            self.assertIn(b"/join", r.data)
        self.assertEqual(
            c.get("/login", base_url="http://other.localhost:5050").status_code, 400
        )
        live = create_app(self.v, secrets.token_hex(32))
        self.assertNotIn("/join", [rule.rule for rule in live.url_map.iter_rules()])
        reply = live.test_client().get(
            "/login", base_url="https://app.mycloudvault.tech"
        )
        self.assertEqual(reply.status_code, 200)
        self.assertNotIn(b"/join", reply.data)
        self.assertIn(b"MyCloudVault", reply.data)

    def test_invite_and_csrf(self):
        app, codes = local_workspace(self.path)
        client = app.test_client()
        first = codes[0]

        def join(code, name, password, csrf=True):
            client.get("/join")
            with client.session_transaction() as ss:
                token = ss["csrf"]
            return client.post(
                "/join",
                data=dict(
                    invitation=code,
                    name=name,
                    login=name,
                    password=password,
                    repeat=password,
                    csrf=token if csrf else "",
                ),
            ).status_code

        self.assertEqual(join(first, "alex", self.pw, False), 403)
        self.assertEqual(join(first, "alex", "short"), 400)
        self.assertEqual(join("no", "alex", self.pw), 403)
        self.assertEqual(join(first, "alex", self.pw), 303)
        self.assertEqual(join(first, "sam", self.pw), 403)
        self.assertEqual(join(codes[0], "sam", self.pw), 303)
        self.assertFalse(local_workspace(self.path)[1])
        self.assertNotIn(self.pw.encode(), self.path.read_bytes())
        self.assertNotIn(first.encode(), self.path.read_bytes())

    def test_persistence_and_version_order(self):
        a, b, d = self.pair()
        self.v.share(a, d, "sam")
        self.v.upload(a, "Plan2.txt", b"two", "text/plain", d, 1)
        v = DiskVault(self.path)
        self.assertEqual(v.lookup("ALEX")["user_id"], a)
        self.assertEqual(v.download(b, d, 2)[1]["Body"].read(), b"two")
        v.edit(a, d, 2, restore=1)
        self.assertEqual(v.meta(b, d)["current_version"], 1)
        v.upload(a, "Plan3.txt", b"three", "text/plain", d, 3)
        self.assertEqual([x["number"] for x in v.history(b, d)], [3, 2, 1])
        self.assertEqual(v.listing(b, "shared", "PLAN3")[0]["doc_id"], d)
        self.assertEqual(v.listing(b, "mine", ""), [])

    def test_revoke_and_owner_permissions(self):
        a, b, d = self.pair()
        with self.assertRaises(Problem):
            self.v.download(b, d, 1)
        self.v.share(a, d, "sam")
        with self.assertRaises(Problem):
            self.v.edit(b, d, 1, delete=True)
        with self.assertRaises(Problem):
            self.v.upload(b, "t.txt", b"text", "text/plain", d, 1)
        self.v.share(a, d, "sam", True)
        with self.assertRaises(Problem):
            DiskVault(self.path).download(b, d, 1)
        self.assertEqual(self.v.listing(b, "all", ""), [])

    def test_revision_and_hidden_documents(self):
        a, b, d = self.pair()
        self.v.edit(a, d, 1, title="Report")
        with self.assertRaises(Problem) as e:
            self.v.edit(a, d, 1, delete=True)
        self.assertEqual(e.exception.status, 409)
        self.v.share(a, d, "sam")
        self.v.edit(a, d, 2, delete=True)
        for x in (a, b):
            self.assertFalse(self.v.listing(x, "all", ""))
            with self.assertRaises(Problem):
                self.v.download(x, d, 1)

    def test_integrity_check(self):
        a, _, d = self.pair()
        with self.v.db(True) as c:
            c.execute("UPDATE versions SET content=? WHERE doc_id=?", (b"bad", d))
        for operation in (
            lambda: self.v.download(a, d, 1),
            lambda: self.v.edit(a, d, 1, restore=1),
        ):
            with self.assertRaises(Problem) as e:
                operation()
            self.assertEqual(e.exception.status, 502)

    def test_form_and_restart(self):
        self.pair()
        for k in range(2):
            app, _ = local_workspace(self.path)
            c = app.test_client()
            c.get("/login")

            def post(endpoint, c=c, **payload):
                with c.session_transaction() as ss:
                    payload["csrf"] = ss["csrf"]
                return c.post(endpoint, data=payload)

            self.assertEqual(
                post("/login", login="alex", password=self.pw).status_code, 303
            )
            self.assertEqual(c.get("/dependencies").status_code, 200)
            self.assertEqual(c.get("/").status_code, 200)
            if not k:
                u = post("/upload", file=(io.BytesIO(b"text"), "Memo.txt"))
                path = u.location
                self.assertEqual(u.status_code, 303)
            page = c.get(path)
            self.assertIn(b"Memo.txt", page.data)
            self.assertIn(b"10 MiB per file", page.data)
            self.assertEqual(c.get(path + "/download/1").data, b"text")
