"""Operator functions for a new, reviewed data stack. No CLI or automatic AWS session.

Use only from the emulator now. Live wiring needs independent account, budget,
stack ownership, freshness, plan and stop-time checks.
"""

import base64
import hashlib
import secrets
from pathlib import Path

from app.store import read_bytes


def initialise(vault, ssm, passwords, release):
    if (
        set(passwords) != {"alex", "sam"}
        or len(set(passwords.values())) != 2
        or any(len(v) < 16 for v in passwords.values())
    ):
        raise ValueError("Two distinct test passwords required")
    if any(vault.lookup(k) for k in passwords):
        raise RuntimeError("Existing data. Inspect before continuing.")
    status = vault.s3.get_bucket_versioning(Bucket=vault.bucket)
    if status.get("Status") != "Enabled":
        raise RuntimeError("Versioning required")
    data = Path(release).read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if Path(release).name != "release-" + digest + ".tar.gz":
        raise ValueError("Release checksum mismatch")
    key = "releases/" + digest + ".tar.gz"
    for k, b in [(key, data), ("documents/_checks/ready.txt", b"cloudvault-ready-v1")]:
        result = vault.s3.put_object(
            Bucket=vault.bucket,
            Key=k,
            Body=b,
            ServerSideEncryption="AES256",
            IfNoneMatch="*",
            ChecksumSHA256=base64.b64encode(hashlib.sha256(b).digest()).decode(),
        )
        vid = result.get("VersionId")
        if (
            not vid
            or vid == "null"
            or read_bytes(
                vault.s3.get_object(Bucket=vault.bucket, Key=k, VersionId=vid)
            )
            != b
        ):
            raise RuntimeError("Cannot confirm stored bytes")
    ssm.put_parameter(
        Name="/cloudvault/session-key",
        Type="SecureString",
        Value=secrets.token_urlsafe(48),
        Overwrite=False,
        Tier="Standard",
    )
    for user, name in [("alex", "Alex Tan"), ("sam", "Sam Lee")]:
        vault.provision(user, name, passwords[user])
    return {"ReleaseKey": key, "ReleaseSha256": digest}


def inspect_references(vault):
    """Read-only operator audit with writes paused. Include soft-deleted rows.

    The runtime must not receive Scan, ListBucketVersions or DeleteObject.
    Only check the active project prefix. Never automatically delete a candidate.
    """
    versions = []
    for page in vault.db.get_paginator("scan").paginate(
        TableName=vault.d, ConsistentRead=True
    ):
        versions.extend(x for x in page["Items"] if x["sk"]["S"].startswith("VERSION#"))
    references = {
        (x["object_key"]["S"], x["version_id"]["S"]): x["sha256"]["S"] for x in versions
    }
    actual = set()
    markers = 0
    for page in vault.s3.get_paginator("list_object_versions").paginate(
        Bucket=vault.bucket, Prefix="documents/"
    ):
        markers += len(page.get("DeleteMarkers", []))
        actual.update(
            (x["Key"], x["VersionId"])
            for x in page.get("Versions", [])
            if not x["Key"].startswith("documents/_checks/")
        )
    mismatches = 0
    for k, vid in actual & references.keys():
        data = read_bytes(
            vault.s3.get_object(Bucket=vault.bucket, Key=k, VersionId=vid)
        )
        if hashlib.sha256(data).hexdigest() != references[(k, vid)]:
            mismatches += 1
    return dict(
        version_rows=len(versions),
        duplicate_references=len(versions) - len(references),
        missing=len(references.keys() - actual),
        unreferenced_candidates=len(actual - references.keys()),
        checksum_mismatches=mismatches,
        delete_markers=markers,
    )
