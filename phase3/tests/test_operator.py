import json
import secrets
import subprocess
import unittest
from unittest.mock import patch

from werkzeug.security import check_password_hash

from app.local import demo, isolated
from scripts import preflight
from scripts.baseline import summary
from scripts.build import build
from scripts.provision import initialise, inspect_references


class Operations(unittest.TestCase):
    def test_seed_and_refuse_second_run(self):
        with isolated() as (v, s):
            ssm = s.client("ssm")
            p = {"alex": secrets.token_urlsafe(18), "sam": secrets.token_urlsafe(18)}
            path, digest = build()
            result = initialise(v, ssm, p, path)
            self.assertEqual(result["ReleaseSha256"], digest)
            for k in p:
                self.assertTrue(check_password_hash(v.lookup(k)["password_hash"], p[k]))
            secret = ssm.get_parameter(
                Name="/cloudvault/session-key", WithDecryption=True
            )["Parameter"]
            self.assertEqual(secret["Type"], "SecureString")
            self.assertGreater(len(secret["Value"]), 32)
            with self.assertRaisesRegex(RuntimeError, "Existing data"):
                initialise(v, ssm, p, path)

    def test_inventory_preserves_retained_versions(self):
        with demo() as (v, _):
            uid = v.lookup("alex")["user_id"]
            d = v.upload(uid, "ok.txt", b"old", "text/plain")
            v.edit(uid, d, 1, delete=True)
            v.s3.put_object(
                Bucket=v.bucket, Key="documents/uncommitted", Body=b"orphan"
            )
            for _ in range(2):
                result = inspect_references(v)
                self.assertEqual(result["version_rows"], 1)
                self.assertEqual(result["unreferenced_candidates"], 1)
                self.assertEqual(result["missing"] + result["checksum_mismatches"], 0)

    def test_cli_blocks_mutations_and_raw_output(self):
        with self.assertRaises(ValueError):
            preflight.query("cloudformation", "create-stack")
        with patch(
            "scripts.preflight.subprocess.run",
            side_effect=subprocess.TimeoutExpired("aws", 40),
        ):
            self.assertIsNone(preflight.query("sts", "get-caller-identity"))
        with (
            patch("scripts.preflight.shutil.which", return_value="aws"),
            patch("scripts.preflight.query", return_value={"Account": "invalid"}) as fn,
        ):
            result = preflight.run()
            self.assertIn("blocked", result)
            self.assertNotIn("invalid", json.dumps(result))
            self.assertEqual(fn.call_count, 1)

    def test_workload_counts_errors_and_dropped_slots(self):
        data = [
            dict(status=s, latency_ms=n, lag_ms=0)
            for n, s in enumerate([200, 200, 500, 0, -1])
        ]
        result = summary(data, 5)
        self.assertEqual(
            (result["successful"], result["dispatched"], result["errors_pct"]),
            (2, 4, 60),
        )
        self.assertEqual(result["p95_ms"], 1)
