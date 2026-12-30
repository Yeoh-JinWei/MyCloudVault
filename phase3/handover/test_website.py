"""No live AWS requests. Test the actual generated EC2 code with Moto tables and Flask."""

import io
import json
import re
import secrets
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

import bundle
import runner as r
import web


class Release(unittest.TestCase):
    def test_current_tree(self):
        from scripts.build import build

        self.assertEqual(build()[1], r.DEVICE_RELEASE)
        self.assertNotEqual(r.DEVICE_RELEASE, r.BASE_RELEASE)
        self.assertEqual(r.digest(bundle.bundle()), r.RELEASE)
        with tarfile.open(fileobj=io.BytesIO(bundle.bundle())) as arch:
            self.assertIn("app/templates/join.html", arch.getnames())
            self.assertFalse(
                any(
                    "sqlite" in path
                    or "local" in path
                    or "disk.py" in path
                    or "private" in path
                    for path in arch.getnames()
                )
            )

    def test_source_preflight(self):
        real = r.read

        def offline(path):
            if path.name in (
                "performance-result.json",
                "resilience-result.json",
                "access-result.json",
                "workspace-result.json",
                "quality-result.json",
                "reliability-result.json",
                "actions-result.json",
                "organiser-result.json",
                "uploadfix-result.json",
            ):
                return {"cleanup": {"status": "COMPUTE_REMOVED"}}
            return real(path)

        with patch.object(r, "read", side_effect=offline):
            self.assertTrue(r.verify_source().is_file())

    def test_scoped_iam_and_load_balancer_alarm(self):
        base = json.loads((r.ROOT / "deploy" / "compute.json").read_text())
        new = json.loads(r.template("compute"))
        rules = new["Resources"]["RuntimeRole"]["Properties"]["Policies"][0][
            "PolicyDocument"
        ]["Statement"]
        endpoint = new["Resources"]["DdbEndpoint"]["Properties"]["PolicyDocument"][
            "Statement"
        ]
        for keys in (["LOGIN#*"], ["MEMBER#*"]):
            row = rules.pop()
            self.assertEqual(endpoint.pop(), dict(row, Principal="*"))
            self.assertEqual(
                row["Action"],
                [
                    "dynamodb:ConditionCheckItem"
                    if keys == ["LOGIN#*"]
                    else "dynamodb:PutItem"
                ],
            )
            self.assertTrue(
                row["Resource"]["Fn::Sub"].endswith("table/cloudvault-users")
            )
            self.assertEqual(
                row["Condition"]["ForAllValues:StringLike"]["dynamodb:LeadingKeys"],
                keys,
            )
            self.assertEqual(
                row["Condition"]["ForAnyValue:StringEquals"][
                    "dynamodb:EnclosingOperation"
                ],
                "TransactWriteItems",
            )
        alarm = new["Resources"].pop("LoadBalancerErrorAlarm")["Properties"]
        self.assertEqual(alarm["MetricName"], "HTTPCode_ELB_5XX_Count")
        self.assertEqual([d["Name"] for d in alarm["Dimensions"]], ["LoadBalancer"])
        self.assertEqual(base, new)

    def test_wrong_destination(self):
        for value in [
            "example.org",
            "app.mycloudvault.tech",
            "a.ap-southeast-2.elb.amazonaws.com.fake",
        ]:
            with self.assertRaises(r.Stop):
                web.destination(value)

    def test_price_unknown(self):
        with patch("scripts.preflight.rates", return_value={}):
            with self.assertRaises(r.Stop):
                r.check_rates({})

    def test_release_collision(self):
        store = Mock()
        store.get_object.return_value = {
            "Body": io.BytesIO(b"wrong"),
            "VersionId": "abc",
            "ServerSideEncryption": "AES256",
        }
        with self.assertRaises(r.Stop):
            r.verify_release(store, "000000000000", "bucket", {})
        store.put_object.assert_not_called()


class CloudAccounts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import importlib.util

        from app.local import isolated

        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        temp = Path(cls.temp.name)
        with tarfile.open(fileobj=io.BytesIO(bundle.bundle())) as arch:
            arch.extractall(temp, filter="data")
        spec = importlib.util.spec_from_file_location(
            "awsweb_test_app", temp / "app" / "__init__.py"
        )
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        from awsweb_test_app.registration import JoinVault, enable

        ctx = isolated()
        vault, s = ctx.__enter__()
        cls.addClassCleanup(ctx.__exit__, None, None, None)
        cls.vault = JoinVault(s, vault.bucket)
        cls.vault.provision("alex", "Alex", secrets.token_urlsafe(24))
        cls.apps = []
        shared = secrets.token_hex(32)
        for i in range(2):
            instance = JoinVault(s, vault.bucket)
            app = mod.create_app(instance, shared, node=str(i))
            enable(app, instance)
            app.testing = True
            cls.apps.append(app)

    def setUp(self):
        self.c = self.apps[0].test_client()
        self.d = self.apps[1].test_client()
        self.pw = secrets.token_urlsafe(20)

    def send(self, c, path, form=None):
        return c.open(
            path,
            base_url=web.ORIGIN,
            method="GET" if form is None else "POST",
            data=form,
        )

    def post(self, c, page, path, **args):
        data = self.send(c, page).data
        args["csrf"] = re.search(rb'name="csrf" value="([^"]+)"', data)[1].decode()
        return self.send(c, path, args)

    def join(self, c, login):
        return self.post(
            c,
            "/join",
            "/join",
            name="Tester",
            login=login,
            password=self.pw,
            repeat=self.pw,
        ).status_code

    def test_form_and_csrf(self):
        form = self.send(self.c, "/join").data
        self.assertNotIn(b"invitation", form.lower())
        for field in ("name", "login", "password", "repeat"):
            self.assertIn(('name="' + field + '"').encode(), form)
        self.assertEqual(self.send(self.c, "/join", {}).status_code, 403)
        self.assertEqual(self.join(self.c, "invalid space"), 400)

    def test_retry_after_validation_error(self):
        res = self.post(
            self.c,
            "/join",
            "/join",
            name="Tester",
            login="retryme",
            password=self.pw,
            repeat="mismatch",
        )
        self.assertEqual(res.status_code, 400)
        self.assertNotIn(b"invitation", res.data.lower())
        self.assertEqual(self.join(self.c, "retryme"), 303)

    def test_shared_signup_limit(self):
        with patch("app.store.time.time", return_value=2000000000):
            for _ in range(6):
                self.assertTrue(self.vault.reserve_login("REGISTRATION"))
            self.assertEqual(self.join(self.d, "limited"), 429)
            self.assertIsNone(self.vault.lookup("limited"))
            self.assertTrue(
                self.vault.reserve_login(self.vault.lookup("alex")["user_id"])
            )

    def test_legacy_and_new_collision(self):
        self.assertEqual(self.join(self.c, "Alex"), 409)
        self.assertEqual(self.join(self.c, "newuser"), 303)
        self.assertEqual(self.join(self.d, "NewUser"), 409)

    def test_cross_server_account_and_files(self):
        self.assertEqual(self.join(self.c, "teamone"), 303)
        self.assertEqual(
            self.post(
                self.d, "/login", "/login", login="TeamOne", password=self.pw
            ).status_code,
            303,
        )
        res = self.post(
            self.d, "/", "/upload", file=(io.BytesIO(b"content"), "notes.txt")
        )
        self.assertEqual(res.status_code, 303)
        self.assertEqual(
            self.send(self.d, res.location + "/download/1").data, b"content"
        )
        link = res.location.rsplit("/", 1)[1] + "-1"
        selected = self.post(self.d, "/", "/download-selected", item=link)
        self.assertEqual(selected.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(selected.data)) as arch:
            self.assertEqual(arch.read(arch.namelist()[0]), b"content")
        self.assertEqual(
            self.post(
                self.d, res.location, res.location + "/share", recipient="alex"
            ).status_code,
            303,
        )
        self.assertEqual(
            self.post(
                self.d, res.location, res.location + "/revoke", recipient="alex"
            ).status_code,
            303,
        )

    def test_aws_recovery_shares_and_activity(self):
        from awsweb_test_app.store import Problem

        v = self.vault
        uid = v.provision("custodian", "Custodian", self.pw)
        rid = v.lookup("alex")["user_id"]
        d = v.upload(uid, "plan.txt", b"one", "text/plain")
        v.upload(uid, "plan.txt", b"two", "text/plain", d, 1)
        v.share(uid, d, "alex")
        self.assertEqual(v.meta(rid, d)["current_version"], 2)
        v.edit(uid, d, 2, delete=True)
        self.assertTrue(v.owned(uid)[0]["deleted"])
        with self.assertRaises(Problem):
            v.recover(rid, d, 3)
        with self.assertRaises(Problem):
            v.recover(uid, d, 2)
        v.recover(uid, d, 3)
        with self.assertRaises(Problem):
            v.meta(rid, d)
        self.assertEqual(list(v.recipients(uid, d)), [])
        v.share(uid, d, "alex")
        self.assertEqual(v.meta(rid, d)["current_version"], 2)
        self.assertEqual(len(v.activity(uid, d)), 6)
        with self.assertRaises(Problem):
            v.activity(rid, d)
        self.assertEqual(
            self.post(
                self.c, "/login", "/login", login="custodian", password=self.pw
            ).status_code,
            303,
        )
        self.assertEqual(self.send(self.c, f"/files/{d}/2/preview").json["text"], "two")
        self.assertEqual(
            self.post(
                self.c, "/", "/organise", action="new", name="Shared storage"
            ).status_code,
            303,
        )
        self.assertEqual(
            self.post(self.c, "/", "/organise", action="pins", doc=d).status_code, 303
        )
        self.assertEqual(
            self.post(
                self.d, "/login", "/login", login="custodian", password=self.pw
            ).status_code,
            303,
        )
        page = self.send(self.d, "/?scope=pinned").data
        self.assertIn(b"Shared storage", page)
        self.assertIn(b"plan.txt", page)
        self.assertIn(b"Recovered privately", self.send(self.d, "/documents/" + d).data)
        with self.assertRaises(Problem):
            v.save_preferences(uid, 1, "{}")

    def test_cross_node_duplicate_with_stale_index_and_race(self):
        from awsweb_test_app.store import conflict, read_bytes

        v = self.vault
        uid = v.provision("twowriters", "Writers", self.pw)
        original = v.transact
        concurrent = []

        def competing(batch, token=None):
            if not concurrent:
                with patch.object(v, "transact", side_effect=original):
                    concurrent.append(v.upload(uid, "Notes.csv", b"first", "text/csv"))
                raise conflict()
            return original(batch, token)

        with (
            patch.object(v, "owned", return_value=[]),
            patch.object(v, "transact", side_effect=competing),
        ):
            second = v.upload(uid, "Notes.csv", b"second", "text/csv")
        self.assertEqual(v.meta(uid, concurrent[0])["title"], "Notes.csv")
        self.assertEqual(v.meta(uid, second)["title"], "Notes (1).csv")
        self.assertEqual(read_bytes(v.download(uid, second, 1)[1]), b"second")
        self.assertEqual(read_bytes(v.download(uid, concurrent[0], 1)[1]), b"first")
        for client in (self.c, self.d):
            self.assertEqual(
                self.post(
                    client, "/login", "/login", login="twowriters", password=self.pw
                ).status_code,
                303,
            )
        res = self.post(
            self.d, "/", "/upload", file=(io.BytesIO(b"third"), "Notes.csv")
        )
        self.assertIn(b"Notes (2).csv", self.send(self.c, res.location).data)
        self.assertEqual(self.send(self.c, res.location + "/download/1").data, b"third")

    def test_z_multi_move_across_cloud_servers(self):
        username = "pairtester"
        uid = self.vault.provision(username, "Pair Tester", self.pw)
        for c in (self.c, self.d):
            self.assertEqual(
                self.post(
                    c, "/login", "/login", login=username, password=self.pw
                ).status_code,
                303,
            )
        docs = [
            self.vault.upload(uid, name, b"test", "text/plain")
            for name in ("first.txt", "second.txt")
        ]
        folder = self.post(
            self.c, "/", "/organise", action="new", name="Both"
        ).location.split("folder=")[1]
        self.assertEqual(
            self.post(
                self.d,
                "/",
                "/organise",
                action="move",
                folder=folder,
                item=[d + "-1" for d in docs],
            ).status_code,
            303,
        )
        for doc in docs:
            self.assertIn(doc.encode(), self.send(self.c, "/?folder=" + folder).data)
        self.assertEqual(
            self.post(
                self.c,
                "/",
                "/organise",
                action="move",
                folder="",
                item=[d + "-1" for d in docs],
            ).status_code,
            303,
        )
        for doc in docs:
            self.assertNotIn(doc.encode(), self.send(self.d, "/?folder=" + folder).data)
