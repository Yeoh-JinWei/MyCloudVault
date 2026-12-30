"""Safety tests use mocks and local files exclusively."""

import json
import tempfile
import time
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import runner as r
from botocore.exceptions import ClientError


class Guard(unittest.TestCase):
    def setUp(self):
        self.token = "abc0123456789def"
        self.kind = "compute"
        self.name = r.names(self.token, self.kind)
        self.state = {
            "start": time.time(),
            "token": self.token,
            "bucket": "cloudvault-int-" + self.token,
            "compute_attempt": time.time(),
        }
        self.acct = "000000000000"
        self.arn = (
            "arn:aws:cloudformation:ap-southeast-2:"
            + self.acct
            + ":stack/"
            + self.name
            + "/example"
        )
        self.stack = {
            "StackId": self.arn,
            "StackName": self.name,
            "CreationTime": datetime.now(UTC),
            "StackStatus": "CREATE_COMPLETE",
            "Tags": [
                {"Key": "CloudVaultRun", "Value": self.token},
                {"Key": "Project", "Value": "CloudVault"},
            ],
            "Parameters": [
                {"ParameterKey": k, "ParameterValue": v}
                for k, v in {
                    "ReleaseSha256": r.RELEASE,
                    "CapacityMode": "adaptive",
                    "BucketName": "cloudvault-int-" + self.token,
                }.items()
            ],
        }
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cwd = Path(self.temp.name)
        self.cf = Mock()
        self.cf.describe_stacks.return_value = {"Stacks": [self.stack]}
        self.cf.get_paginator.return_value.paginate.return_value = [
            {"StackResourceSummaries": []}
        ]
        for m in [
            patch.object(r, "client", return_value=self.cf),
            patch.object(r, "STATE", self.cwd / "trial.json"),
            patch.object(r.time, "sleep"),
            patch.object(r, "audit", return_value={"instances": 0}),
        ]:
            m.start()
            self.addCleanup(m.stop)
        if not (r.ROOT / "deploy").exists():
            m = patch.object(r, "ROOT", r.ROOT.parent / "phase3")
            m.start()
            self.addCleanup(m.stop)

    def test_validated_release_templates(self):
        for k in ["data", "compute"]:
            t = json.loads(r.template(k))
            self.assertEqual(
                t["Parameters"]["DeploymentApproval"]["Default"], "NOT_APPROVED"
            )
        self.assertEqual(
            json.loads(r.template("compute"))["Parameters"]["CapacityMode"]["Default"],
            "fixed",
        )

    def test_init_window(self):
        for t in [-5, 1561, 3000]:
            with self.assertRaises(r.Stop):
                r.alive({"start": time.time() - t}, 26)

    def test_no_compute_attempt_means_no_delete(self):
        result = r.cleanup(None, self.acct, {"token": self.token})
        self.assertEqual(result["status"], "NO_COMPUTE_ATTEMPT")
        self.cf.delete_stack.assert_not_called()

    def test_wrong_scope_cannot_be_deleted(self):
        for ch in [
            {"StackName": r.names(self.token, "data")},
            {"StackId": self.arn.replace("southeast-2", "east-1")},
            {"StackId": self.arn.replace(self.acct, "111111111111")},
            {"Tags": []},
            {"Tags": [{"Key": "Project", "Value": "CloudVault"}]},
            {"Parameters": []},
            {"CreationTime": datetime.now(UTC) - timedelta(days=1)},
        ]:
            self.cf.describe_stacks.return_value = {"Stacks": [{**self.stack, **ch}]}
            with self.assertRaises(r.Stop):
                r.cleanup(None, self.acct, self.state)
        self.cf.delete_stack.assert_not_called()

    def test_mutated_stack_arn(self):
        self.state["compute"] = self.arn + "different"
        with self.assertRaises(r.Stop):
            r.cleanup(None, self.acct, self.state)
        self.cf.delete_stack.assert_not_called()

    def test_unexpected_resource_stops_delete(self):
        self.cf.get_paginator.return_value.paginate.return_value = [
            {"StackResourceSummaries": [{"LogicalResourceId": "Bucket"}]}
        ]
        with self.assertRaises(r.Stop):
            r.cleanup(None, self.acct, self.state)
        self.cf.delete_stack.assert_not_called()

    def test_scoped_delete_and_poll(self):
        self.cf.describe_stacks.side_effect = [
            {"Stacks": [{**self.stack, "StackStatus": s}]}
            for s in ["CREATE_COMPLETE", "DELETE_IN_PROGRESS", "DELETE_COMPLETE"]
        ]
        result = r.cleanup(None, self.acct, self.state)
        self.assertEqual(result["status"], "COMPUTE_REMOVED")
        self.cf.delete_stack.assert_called_once_with(
            StackName=self.arn, ClientRequestToken="finish-" + self.token
        )
        r.audit.assert_called_once()

    def test_delete_failure_not_success(self):
        self.stack["StackStatus"] = "DELETE_FAILED"
        self.cf.describe_stack_events.return_value = {"StackEvents": []}
        self.assertEqual(
            r.cleanup(None, self.acct, self.state)["status"], "DELETE_FAILED"
        )
        self.cf.delete_stack.assert_not_called()

    def test_cleanup_after_lost_create_response(self):
        self.cf.describe_stacks.side_effect = [
            {"Stacks": [self.stack]},
            {"Stacks": [{**self.stack, "StackStatus": "DELETE_COMPLETE"}]},
        ]
        self.assertNotIn("compute", self.state)
        r.cleanup(None, self.acct, self.state)
        self.cf.delete_stack.assert_called_once()
        self.assertEqual(self.state["compute"], self.arn)

    def test_free_plan_only(self):
        for p in [
            ("PAID", "ACTIVE", 140),
            ("FREE", "EXPIRED", 100),
            ("FREE", "ACTIVE", 0),
        ]:
            self.cf.get_account_plan_state.return_value = {
                "accountPlanType": p[0],
                "accountPlanStatus": p[1],
                "accountPlanRemainingCredits": {"amount": p[2]},
                "accountPlanExpirationDate": r.DEADLINE + timedelta(days=1),
            }
            with self.assertRaises(r.Stop):
                r.plan(None)

    def test_collision_fails_closed(self):
        with self.assertRaises(r.Stop):
            r.absent(lambda: {}, "NoSuchEntity")
        for value in ["NoSuchEntity", "AccessDenied"]:
            err = ClientError({"Error": {"Code": value}}, "GetRole")
            if value == "AccessDenied":
                with self.assertRaises(ClientError):
                    r.absent(Mock(side_effect=err), "NoSuchEntity")
            else:
                r.absent(Mock(side_effect=err), "NoSuchEntity")

    def test_timeout_prevents_compute(self):
        self.state.pop("compute_attempt")
        self.state["start"] -= 27 * 60
        with self.assertRaises(r.Stop):
            r.deploy(None, self.acct, self.state, "compute", {}, {})
        self.cf.create_stack.assert_not_called()

    def test_no_plan_unapproved_writes(self):
        with (
            patch.object(r, "verify_source", return_value="bundle"),
            patch.object(r, "account", return_value=(None, self.acct)),
            patch.object(r, "retained", return_value=("bucket", "demo")),
            patch.object(r, "inspect", return_value=({}, 100)),
            patch.object(r, "verify_release"),
            patch.object(r, "trial") as trial,
            patch.object(
                r,
                "check_rates",
                side_effect=lambda report: report.update(one_hour_core_model_usd=0.1),
            ),
            patch("socket.getaddrinfo", return_value=[]),
            patch.object(r, "say"),
            patch.object(r, "save"),
            patch.object(r, "datetime", wraps=datetime) as clock,
            patch.object(r, "HOME", self.cwd / "none"),
            patch.object(r, "PUBLIC", self.cwd / "public.json"),
            patch.object(r.sys, "argv", ["runner.py", "plan"]),
            patch.object(r.os, "name", "nt"),
        ):
            clock.now.return_value = datetime(2026, 12, 29, tzinfo=UTC)
            self.assertEqual(r.main(), 0)
            trial.assert_not_called()

    def test_modelled_aws_methods(self):
        import botocore.session

        model = botocore.session.get_session()
        calls = {
            "freetier": ["GetAccountPlanState"],
            "acm": ["ListCertificates", "DescribeCertificate"],
            "ssm": ["GetParameter", "PutParameter"],
            "ec2": [
                "DescribeInstances",
                "DescribeInstanceTypeOfferings",
                "DescribeVolumes",
                "DescribeImages",
                "DescribeNetworkInterfaces",
                "DescribeVpcs",
            ],
            "iam": ["GetRole", "GetInstanceProfile"],
            "cloudformation": [
                "ValidateTemplate",
                "CreateStack",
                "DescribeStacks",
                "ListStackResources",
                "DescribeStackEvents",
                "DeleteStack",
            ],
            "s3": [
                "GetBucketVersioning",
                "GetPublicAccessBlock",
                "GetBucketPolicyStatus",
                "GetBucketEncryption",
            ],
            "dynamodb": ["DescribeContinuousBackups", "DescribeTable"],
            "logs": ["FilterLogEvents", "DescribeLogGroups"],
            "elbv2": ["DescribeLoadBalancers", "DescribeTargetHealth"],
            "autoscaling": ["DescribeAutoScalingGroups"],
            "service-quotas": ["GetServiceQuota"],
            "cloudwatch": ["DescribeAlarms", "GetMetricStatistics"],
        }
        for svc, ops in calls.items():
            self.assertTrue(
                set(ops) <= set(model.get_service_model(svc).operation_names), svc
            )

    def test_compute_creation_request(self):
        self.state.pop("compute_attempt")
        self.cf.create_stack.return_value = {"StackId": self.arn}
        import botocore.session
        from botocore.validate import validate_parameters

        with patch.object(r, "say"):
            r.deploy(
                None,
                self.acct,
                self.state,
                "compute",
                {
                    "ReleaseSha256": r.RELEASE,
                    "CapacityMode": "adaptive",
                    "BucketName": "cloudvault-int-" + self.token,
                },
                {},
            )
        request = self.cf.create_stack.call_args.kwargs
        validate_parameters(
            request,
            botocore.session.get_session()
            .get_service_model("cloudformation")
            .operation_model("CreateStack")
            .input_shape,
        )
        self.assertEqual(request["OnFailure"], "ROLLBACK")
        self.assertEqual(request["StackName"], self.name)
        self.assertEqual(request["TimeoutInMinutes"], 14)
        self.assertIn("CAPABILITY_NAMED_IAM", request["Capabilities"])
        self.assertIn("compute_attempt", r.read(self.cwd / "trial.json"))

    def test_ongoing_cleanup_observed(self):
        self.cf.describe_stacks.side_effect = [
            {"Stacks": [{**self.stack, "StackStatus": s}]}
            for s in ["DELETE_IN_PROGRESS", "DELETE_COMPLETE"]
        ]
        status = r.cleanup(None, self.acct, self.state)
        self.cf.delete_stack.assert_not_called()
        self.assertEqual(status["status"], "COMPUTE_REMOVED")

    def test_remaining_resources_rechecked(self):
        self.stack["StackStatus"] = "DELETE_COMPLETE"
        r.audit.side_effect = [{"groups": 1}, {"groups": 0}]
        self.assertEqual(
            r.cleanup(None, self.acct, self.state)["remaining"], {"groups": 0}
        )
        self.assertEqual(r.audit.call_count, 2)

    def test_missing_record_cannot_be_declared_clean(self):
        self.state["compute"] = self.arn
        self.cf.describe_stacks.side_effect = ClientError(
            {"Error": {"Code": "ValidationError", "Message": "Stack does not exist"}},
            "DescribeStacks",
        )
        with self.assertRaises(r.Stop):
            r.cleanup(None, self.acct, self.state)
        self.cf.delete_stack.assert_not_called()

    def test_adaptive_cleanup_keeps_bucket_guard(self):
        for item in self.stack["Parameters"]:
            if item["ParameterKey"] == "CapacityMode":
                item["ParameterValue"] = "adaptive"
        self.assertEqual(
            r.scope(self.stack, self.state, "compute", self.acct), self.arn
        )
        with self.assertRaises(r.Stop):
            r.scope(
                self.stack, {**self.state, "bucket": "unknown"}, "compute", self.acct
            )

    def test_aggregate_alarm_counts_only(self):
        cw = Mock()
        start = datetime.now(UTC)
        cw.get_metric_statistics.return_value = {
            "Datapoints": [{"Timestamp": start, "Sum": 2}]
        }
        counts = r.error_counts(
            cw,
            "arn:aws:elasticloadbalancing:ap-southeast-2:000000000000:loadbalancer/app/example/abcd",
            start,
            start + timedelta(minutes=5),
        )
        self.assertEqual(counts["502"][0]["count"], 2)
        self.assertNotIn("arn:", json.dumps(counts))
        self.assertEqual(cw.get_metric_statistics.call_count, 5)
        with self.assertRaises(r.Stop):
            r.error_counts(cw, "bad", start, start + timedelta(minutes=2))
