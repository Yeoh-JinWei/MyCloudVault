"""Offline suite. Local Moto tables and stubbed control-plane calls only."""

import json
import time
import unittest
from unittest.mock import Mock, patch

import botocore.session
import restore as x
from botocore.exceptions import ClientError
from botocore.validate import validate_parameters
from workflow import Stop, digest

from app.local import demo
from app.store import Vault, key, version


def check(svc, op, params):
    model = botocore.session.get_session().get_service_model(svc)
    validate_parameters(params, model.operation_model(op).input_shape)


class Guard(unittest.TestCase):
    def setUp(self):
        self.acct = "123456789012"
        self.st = dict(
            point=x.POINT.isoformat(),
            account_hash=digest(self.acct.encode()),
            token="a" * 24,
            start=time.time() - 140,
            requests={"users": dict(at=time.time() - 138, id="copy")},
        )
        self.name = x.prefix(self.st) + "users"
        self.table = dict(
            TableName=self.name,
            TableId="copy",
            TableArn=x.arn(self.acct, self.name),
            CreationDateTime=x.datetime.now(x.UTC) - x.timedelta(seconds=135),
            TableStatus="ACTIVE",
            RestoreSummary=dict(
                SourceTableArn=x.arn(self.acct, "cloudvault-users"),
                RestoreDateTime=x.POINT,
            ),
        )
        self.db = Mock()

    def test_request_shapes(self):
        for k in x.KINDS:
            a = x.arguments(self.st, k)
            self.assertEqual(a["SourceTableName"], "cloudvault-" + k)
            self.assertEqual(a["TargetTableName"], x.prefix(self.st) + k)
            self.assertEqual(
                a["RestoreDateTime"].isoformat(), "2026-12-29T08:05:00+00:00"
            )
            check("dynamodb", "RestoreTableToPointInTime", a)

    def test_wrong_name_arn_account_identity_or_time(self):
        for change in [
            dict(TableName="cloudvault-users"),
            dict(TableArn=x.arn(self.acct, "cloudvault-shares")),
            dict(TableId="changed"),
            dict(DeletionProtectionEnabled=True),
            dict(CreationDateTime=x.POINT - x.timedelta(days=500)),
            dict(RestoreSummary=dict(SourceTableArn="unrelated")),
            dict(RestoreSummary=dict(RestoreDateTime=x.POINT - x.timedelta(seconds=1))),
        ]:
            with self.assertRaises(Stop):
                x.owned(self.st, "users", {**self.table, **change}, self.acct)
        with self.assertRaises(Stop):
            x.owned(self.st, "users", self.table, "000000000000")

    def test_collision_prevents_restore(self):
        self.st["requests"] = {}
        self.db.describe_table.return_value = {"Table": self.table}
        with self.assertRaises(Stop):
            x.create(self.db, self.st, self.acct, {})
        self.db.restore_table_to_point_in_time.assert_not_called()

    def test_rejected_request_not_deleted(self):
        self.st["requests"]["users"]["rejected"] = True
        x.remove(self.db, self.acct, self.st)
        self.db.delete_table.assert_not_called()

    def test_lost_response_needs_provenance(self):
        self.st["requests"]["users"].pop("id")
        with self.assertRaises(Stop):
            x.owned(self.st, "users", {**self.table, "RestoreSummary": {}}, self.acct)
        self.assertEqual(x.owned(self.st, "users", self.table, self.acct), self.name)

    def test_only_delete_owned_and_verify_absence(self):
        absent = ClientError(
            {"Error": {"Code": "ResourceNotFoundException"}}, "DescribeTable"
        )
        self.db.describe_table.side_effect = [
            dict(Table={**self.table, "TableStatus": "CREATING"}),
            dict(Table=self.table),
            dict(Table={**self.table, "TableStatus": "DELETING"}),
            absent,
        ]
        with patch("restore.time.sleep"):
            result = x.remove(self.db, self.acct, self.st)
        self.assertEqual(result["status"], "RESTORE_COPIES_REMOVED")
        self.db.delete_table.assert_called_once_with(TableName=self.name)
        self.assertEqual(self.db.describe_table.call_count, 4)

    def test_foreign_id_stops_delete(self):
        self.db.describe_table.return_value = {
            "Table": {**self.table, "TableId": "new"}
        }
        with self.assertRaises(Stop):
            x.remove(self.db, self.acct, self.st)
        self.db.delete_table.assert_not_called()

    def test_timeout_is_not_cleanup(self):
        self.assertEqual(
            x.remove(self.db, self.acct, self.st, timeout=0)["status"], "UNCONFIRMED"
        )

    def test_no_source_deletes(self):
        for token in ["", "a/b", "cloudvault-users", "0" * 25]:
            with self.assertRaises(Stop):
                x.prefix(dict(token=token))
        with self.assertRaises(Stop):
            x.source("arbitrary")

    def test_pricing(self):
        s = Mock()
        q = s.client.return_value
        dim = dict(pricePerUnit=dict(USD="0.2"), unit="GB")
        q.get_products.return_value = {
            "PriceList": [
                json.dumps(
                    dict(terms=dict(OnDemand={"id": dict(priceDimensions={"x": dim})}))
                )
            ]
        }
        self.assertEqual(x.costs.price(s)["unit"], "GB")
        check("pricing", "GetProducts", q.get_products.call_args.kwargs)
        q.get_products.return_value = {"PriceList": []}
        with self.assertRaises(Stop):
            x.costs.price(s)

    def test_bill_does_not_assume_free(self):
        s = Mock()
        q = s.client.return_value
        q.get_cost_and_usage.return_value = {"ResultsByTime": []}
        self.assertIn("unconfirmed", x.costs.snapshot(s)["status"])
        check("ce", "GetCostAndUsage", q.get_cost_and_usage.call_args.kwargs)
        q.get_cost_and_usage.side_effect = RuntimeError("private")
        out = x.costs.snapshot(s)
        self.assertEqual(out["status"], "unavailable")
        self.assertNotIn("private", str(out))

    def test_table_snapshot_and_dependency_boundaries(self):
        with demo() as (live, pw):
            a, b = [live.lookup(n)["user_id"] for n in ("alex", "sam")]
            doc = live.upload(
                a,
                "Continuity.txt",
                b"CloudVault acknowledged continuity fixture",
                "text/plain",
            )
            live.share(a, doc, "sam")
            v = live.get(live.d, key(doc, version(1)))
            expected = digest((v["object_key"] + "|" + v["version_id"]).encode())
            restored = object.__new__(Vault)
            restored.__dict__.update(live.__dict__)
            cfg = x.read(x.ROOT / "deploy" / "data.json")["Resources"]
            # Copy the prior state to separate synthetic tables without mocking application reads.
            for logical, attr in [("Users", "u"), ("Documents", "d"), ("Shares", "s")]:
                src = getattr(live, attr)
                name = "test-" + src
                setattr(restored, attr, name)
                options = cfg[logical]["Properties"]
                live.db.create_table(
                    TableName=name,
                    **{
                        k: options[k]
                        for k in (
                            "KeySchema",
                            "BillingMode",
                            "AttributeDefinitions",
                            "GlobalSecondaryIndexes",
                        )
                        if k in options
                    },
                )
                for row in live.db.scan(TableName=src)["Items"]:
                    live.db.put_item(TableName=name, Item=row)
            with self.assertRaises(Stop):
                x.verify.current(live, expected)
            live.share(a, doc, "sam", revoke=True)
            live.edit(a, doc, 1, delete=True)
            out = {}
            self.assertEqual(
                x.verify.compare(live, restored, out, expected), (a, b, doc)
            )
            self.assertEqual(
                x.verify.inventory(restored, None, live),
                dict(documents=1, versions_verified=1, bytes_verified=42),
            )
            with patch("logging.Logger.error"):
                results = x.verify.dependencies(restored, a)
            self.assertTrue(results["passed"])
            self.assertEqual(results["s3"], [200, 503])
            self.assertEqual(results["dynamodb"], [200, 503])
            self.assertNotIn(pw["alex"], str(out))
            with self.assertRaises(Stop):
                x.verify.compare(live, restored, {}, "other")
            restored.share(a, doc, "sam", revoke=True)
            with self.assertRaises(Stop):
                x.verify.compare(live, restored, {}, expected)

    def test_three_disposable_names_same_point(self):
        st = dict(self.st, requests={})
        report = dict(restores={})
        tables = {}

        def restore(**req):
            name = req["TargetTableName"]
            row = dict(
                self.table,
                TableName=name,
                TableArn=x.arn(self.acct, name),
                TableId="uid-" + name,
                TableStatus="CREATING",
                RestoreSummary=dict(
                    SourceTableArn=x.arn(self.acct, req["SourceTableName"]),
                    RestoreDateTime=req["RestoreDateTime"],
                ),
            )
            tables[name] = row
            return {"TableDescription": row}

        def describe(TableName):
            if TableName not in tables:
                raise ClientError(
                    {"Error": {"Code": "ResourceNotFoundException"}}, "DescribeTable"
                )
            gs = {
                "users": [],
                "documents": ["OwnerIndex"],
                "shares": ["ShareDocIndex"],
            }[TableName.split("-")[-1]]
            return {
                "Table": dict(
                    tables[TableName],
                    TableStatus="ACTIVE",
                    GlobalSecondaryIndexes=[
                        dict(IndexName=i, IndexStatus="ACTIVE") for i in gs
                    ],
                )
            }

        self.db.describe_table.side_effect = describe
        self.db.restore_table_to_point_in_time.side_effect = restore
        st["start"] = time.time()
        with patch("restore.save"), patch("restore.say"):
            x.create(self.db, st, self.acct, report)
            x.wait_for_tables(self.db, st, self.acct, report)
        self.assertEqual(len(tables), 3)
        self.assertTrue(
            all(v["restore_summary_confirmed"] for v in report["restores"].values())
        )
        self.assertTrue(all(name.startswith(x.prefix(st)) for name in tables))

    def test_early_window_ineligible(self):
        self.st["requests"]["users"]["at"] = self.st["start"] + 360
        with self.assertRaises(Stop):
            x.owned(self.st, "users", self.table, self.acct)
