import json
import secrets
import sys
import unittest
from pathlib import Path
from urllib.parse import urlsplit

import requests

BASE = Path(__file__).resolve().parents[1]
if not (BASE / "app").is_dir():
    BASE = BASE.parent / "phase3"
sys.path.insert(0, str(BASE))
from app import create_app
from app.local import demo
from scripts.provision import inspect_references

from workflow import HOST, Stop, network, workflow


class Checks(unittest.TestCase):
    def test_roundtrip(self):
        with demo() as (vault, passwords):
            secret = secrets.token_hex(32)
            servers = [
                create_app(vault, secret, node=n).test_client(use_cookies=False)
                for n in ("a" * 12, "b" * 12)
            ]
            summary = {}

            def talk(req):
                url = urlsplit(req.url)
                if url.scheme == "http":
                    return 301, {"Location": "https://" + HOST + "/login"}, b"", ""
                client = servers[len(summary["samples"]) % 2]
                response = client.open(
                    req.path_url,
                    base_url="https://" + HOST,
                    method=req.method,
                    headers=dict(req.headers),
                    data=req.body,
                )
                return (
                    response.status_code,
                    requests.structures.CaseInsensitiveDict(response.headers),
                    response.data,
                    "TLSv1.3",
                )

            doc = workflow(talk, passwords, summary, lambda: None)
            self.assertTrue(summary["workflow_complete"])
            self.assertEqual(summary["distinct_processes"], 2)
            self.assertEqual(inspect_references(vault)["version_rows"], 3)
            for x in [
                *passwords.values(),
                secret,
                doc,
                "Set-Cookie",
                "cloudvault-test.txt",
            ]:
                self.assertNotIn(x, json.dumps(summary))

    def test_fail_closed(self):
        with self.assertRaises(Stop):
            network("untrusted.example")
        result = {}
        with self.assertRaises(Stop):
            workflow(
                lambda req: (301, {"Location": "http://example.com"}, b"", ""),
                {},
                result,
                lambda: None,
            )
        self.assertNotIn("workflow_complete", result)
