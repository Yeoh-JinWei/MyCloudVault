import hashlib
import json
import os
import tarfile
import unittest
from unittest.mock import patch

from app.runtime import production
from scripts.build import FILES, ROOT, build


def template(name):
    return json.loads((ROOT / "deploy" / (name + ".json")).read_text())


class Infra(unittest.TestCase):
    def setUp(self):
        self.t = template("compute")
        self.r = self.t["Resources"]

    def test_review_gate_and_cidr(self):
        for t in [self.t, template("data")]:
            self.assertEqual(
                t["Parameters"]["DeploymentApproval"]["Default"], "NOT_APPROVED"
            )
            self.assertIn("ReviewRequired", t["Rules"])
        self.assertTrue(
            self.t["Parameters"]["ApprovedClientCidr"]["AllowedPattern"].endswith("/32")
        )
        ingress = self.r["AppIngress"]["Properties"]
        self.assertEqual(ingress["FromPort"], 8000)
        self.assertEqual(ingress["SourceSecurityGroupId"], {"Ref": "AlbSg"})

    def test_policy_and_dependencies(self):
        a = self.r["Asg"]
        self.assertTrue(
            {
                "Https",
                "S3Endpoint",
                "DdbEndpoint",
                "RouteAssocA",
                "RouteAssocB",
                "AppIngress",
                "AppLogs",
            }
            <= set(a["DependsOn"])
        )
        self.assertEqual(a["Properties"]["HealthCheckType"], "ELB")
        self.assertEqual(self.r["ScalePolicy"]["Condition"], "UseScaling")
        self.assertEqual(self.t["Parameters"]["TargetRequests"]["Default"], 300)
        self.assertEqual(
            self.r["TargetGroup"]["Properties"]["HealthCheckPath"], "/health"
        )
        self.assertEqual(len(a["Properties"]["VPCZoneIdentifier"]), 2)

    def test_narrow_counter_access(self):
        role = self.r["RuntimeRole"]["Properties"]["Policies"][0]["PolicyDocument"][
            "Statement"
        ]
        ep = self.r["DdbEndpoint"]["Properties"]["PolicyDocument"]["Statement"]
        for statements in [role, ep]:
            users = [s for s in statements if "cloudvault-users" in str(s["Resource"])]
            self.assertEqual(
                [s["Action"] for s in users],
                [["dynamodb:GetItem"], ["dynamodb:UpdateItem"]],
            )
            c = users[1]["Condition"]
            self.assertEqual(
                c["ForAllValues:StringLike"]["dynamodb:LeadingKeys"], ["THROTTLE#*"]
            )
            self.assertEqual(
                set(c["ForAllValues:StringEquals"]["dynamodb:Attributes"]),
                {"user_id", "window_min", "attempts"},
            )
            self.assertEqual(
                c["Null"],
                {"dynamodb:LeadingKeys": "false", "dynamodb:Attributes": "false"},
            )
        self.assertNotIn("s3:DeleteObject", str(role))
        self.assertIn("al2023-repos-", str(self.r["S3Endpoint"]))

    def test_retention_and_versioning(self):
        r = template("data")["Resources"]
        for key in ["Users", "Documents", "Shares"]:
            self.assertTrue(
                r[key]["Properties"]["PointInTimeRecoverySpecification"][
                    "PointInTimeRecoveryEnabled"
                ]
            )
            self.assertEqual(r[key]["DeletionPolicy"], "Retain")
        self.assertEqual(
            r["Bucket"]["Properties"]["VersioningConfiguration"]["Status"], "Enabled"
        )
        self.assertTrue(
            all(r["Bucket"]["Properties"]["PublicAccessBlockConfiguration"].values())
        )

    def test_release_contents(self):
        p, digest = build()
        self.assertEqual((p, digest), build())
        self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), digest)
        with tarfile.open(p) as a:
            self.assertEqual(sorted(FILES), a.getnames())
            self.assertNotIn("app/local.py", a.getnames())
            self.assertNotIn(b"\r", a.extractfile("install.sh").read())
            self.assertTrue(all(f.isfile() for f in a))

    def test_runtime_secret_guard(self):
        with (
            patch.dict(
                os.environ,
                {
                    "CLOUDVAULT_REGION": "ap-southeast-2",
                    "CLOUDVAULT_SECRET_PARAMETER": "/cloudvault/session-key",
                    "CLOUDVAULT_BUCKET": "cloudvault-offline",
                },
            ),
            patch("app.runtime.boto3.Session") as s,
        ):
            client = s.return_value
            client.get_credentials.return_value.method = "env"
            with self.assertRaisesRegex(RuntimeError, "role"):
                production()
            client.get_credentials.return_value.method = "iam-role"
            client.client.return_value.get_parameter.return_value = {
                "Parameter": {"Type": "String"}
            }
            with self.assertRaisesRegex(RuntimeError, "SecureString"):
                production()
            client.client.return_value.get_parameter.return_value = {
                "Parameter": {"Type": "SecureString", "Value": "x" * 44}
            }
            with patch(
                "app.runtime.Events", return_value=__import__("logging").NullHandler()
            ):
                app = production()
                self.assertTrue(app.config["SESSION_COOKIE_SECURE"])
                self.assertEqual(app.test_client().get("/health").status_code, 200)
