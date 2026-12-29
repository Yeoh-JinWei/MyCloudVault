"""In-process synthetic sandbox. No credentials, AWS network or disk data required."""

import json
import secrets
from contextlib import contextmanager
from pathlib import Path

from .store import Vault


@contextmanager
def isolated():
    import boto3
    from moto import mock_aws

    with mock_aws(
        config={
            "core": {
                "service_whitelist": ["s3", "dynamodb", "ssm"],
                "mock_credentials": True,
            }
        }
    ):
        ses = boto3.Session(
            region_name="ap-southeast-2",
            aws_access_key_id="testing",
            aws_secret_access_key="testing",
        )
        v = Vault(ses, "cloudvault-offline")
        v.s3.create_bucket(
            Bucket=v.bucket,
            CreateBucketConfiguration={"LocationConstraint": "ap-southeast-2"},
        )
        v.s3.put_bucket_versioning(
            Bucket=v.bucket, VersioningConfiguration={"Status": "Enabled"}
        )
        cfg = json.loads(
            (Path(__file__).resolve().parents[1] / "deploy/data.json").read_text()
        )
        for t in ["Users", "Documents", "Shares"]:
            p = cfg["Resources"][t]["Properties"]
            v.db.create_table(
                **{
                    k: p[k]
                    for k in (
                        "TableName",
                        "AttributeDefinitions",
                        "KeySchema",
                        "BillingMode",
                        "GlobalSecondaryIndexes",
                    )
                    if k in p
                }
            )
        yield v, ses


@contextmanager
def demo(sample=False):
    with isolated() as (v, _session):
        v.s3.put_object(
            Bucket=v.bucket,
            Key="documents/_checks/ready.txt",
            Body=b"cloudvault-ready-v1",
        )
        passwords = {k: secrets.token_urlsafe(14) for k in ["alex", "sam"]}
        a, b = [
            v.provision(k, name, passwords[k])
            for k, name in [("alex", "Alex Tan"), ("sam", "Sam Lee")]
        ]
        if sample:
            for title, body in [
                (
                    "Experiment plan",
                    "Observe latency before and after replacing one node.",
                ),
                (
                    "Project milestones",
                    "Confirm access, collect evidence, rehearse the demo.",
                ),
                ("Meeting notes", "Review the permission model and restore procedure."),
            ]:
                d = v.upload(a, title + ".txt", body.encode(), "text/plain")
            v.share(a, d, "sam")
            d = v.upload(
                b,
                "Reading list.txt",
                b"Cloud security and application design.",
                "text/plain",
            )
            v.share(b, d, "alex")
        yield v, passwords
