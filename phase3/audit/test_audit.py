import json
import unittest
from datetime import timedelta
from unittest.mock import Mock, patch

import botocore.session
import confirm as a
from botocore.validate import validate_parameters


class Audit(unittest.TestCase):
    def setUp(self):
        self.acct = "123456789012"
        self.st = dict(
            token="a" * 24,
            requests={k: {"id": "example"} for k in a.trial.KINDS},
            start=a.trial.POINT.timestamp() + 6500,
        )
        self.start = a.instant(self.st["start"])
        self.end = self.start + timedelta(minutes=5)
        self.r = dict(started=self.start.isoformat(), finished=self.end.isoformat())

    def event(self, k="users", op=a.RESTORE):
        name = a.trial.prefix(self.st) + k
        args = (
            dict(
                targetTableName=name,
                sourceTableName=a.trial.source(k),
                restoreDateTime=a.trial.POINT.timestamp(),
            )
            if op == a.RESTORE
            else dict(tableName=name)
        )
        return dict(
            eventSource="dynamodb.amazonaws.com",
            eventName=op,
            awsRegion=a.REGION,
            recipientAccountId=self.acct,
            eventTime=self.start.isoformat(),
            requestParameters=args,
            userIdentity="sensitive",
        )

    def check(self, x):
        return a.match(x, self.st, self.acct, self.start, self.end)

    def test_scoped(self):
        for changes in [
            dict(eventSource="other"),
            dict(awsRegion="other"),
            dict(errorCode="Denied"),
            dict(recipientAccountId="other"),
            dict(eventTime=a.trial.POINT.isoformat()),
            dict(requestParameters={"targetTableName": "cloudvault-users"}),
        ]:
            self.assertIsNone(self.check({**self.event(), **changes}))

    def test_missing_vs_wrong(self):
        e = self.event()
        e["requestParameters"].pop("restoreDateTime")
        self.assertIsNone(self.check(e)[1]["time_matches"])
        e["requestParameters"]["restoreDateTime"] = 1
        self.assertFalse(self.check(e)[1]["time_matches"])
        e["requestParameters"]["sourceTableName"] = "other"
        self.assertFalse(self.check(e)[1]["source_matches"])

    def test_modes(self):
        for v in [
            "2026-12-29T08:05:00Z",
            "2026-12-29T16:05:00+08:00",
            a.trial.POINT.timestamp() * 1000,
        ]:
            self.assertEqual(a.instant(v), a.trial.POINT)

    def test_minimal_report(self):
        ct = Mock()
        ct.lookup_events.side_effect = [
            {
                "Events": [
                    {
                        "EventId": k + op,
                        "CloudTrailEvent": json.dumps(self.event(k, op)),
                    }
                    for k in a.trial.KINDS
                ]
            }
            for op in [a.RESTORE, a.DELETE]
        ]
        with patch("confirm.time.sleep"):
            data = a.collect(ct, self.st, self.acct, self.r)
        model = botocore.session.get_session().get_service_model("cloudtrail")
        for c in ct.lookup_events.call_args_list:
            validate_parameters(
                c.kwargs, model.operation_model("LookupEvents").input_shape
            )
        self.assertTrue(
            all(
                d["restore"] == "source and time matched" and d["delete_request_seen"]
                for d in data.values()
            )
        )
        for raw in [self.acct, "sensitive", self.st["token"]]:
            self.assertNotIn(raw, json.dumps(data))

    def test_no_events(self):
        ct = Mock()
        ct.lookup_events.return_value = {"Events": []}
        with patch("confirm.time.sleep"):
            data = a.collect(ct, self.st, self.acct, self.r)
        self.assertTrue(
            all(d["restore"] == "incomplete evidence" for d in data.values())
        )

    def test_unknown_time_never_hides_conflict(self):
        e = self.event()
        e["requestParameters"]["restoreDateTime"] = "2026-12-29 08:05:00"
        self.assertIsNone(self.check(e)[1]["time_matches"])
        e["responseElements"] = {
            "tableDescription": {"restoreSummary": {"restoreDateTime": 1}}
        }
        self.assertFalse(self.check(e)[1]["time_matches"])

    def test_conflicting_id(self):
        e = self.event()
        e["responseElements"] = {"tableDescription": {"tableId": "different"}}
        ct = Mock()
        ct.lookup_events.side_effect = [
            {"Events": [{"EventId": "a", "CloudTrailEvent": json.dumps(e)}]},
            {},
        ]
        with patch("confirm.time.sleep"):
            data = a.collect(ct, self.st, self.acct, self.r)
        self.assertEqual(data["users"]["restore"], "review mismatch")
