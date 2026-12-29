"""T07 data and application checks. No passwords, table contents or object keys in reports."""

import secrets
import time
from unittest.mock import patch

from botocore.exceptions import ClientError
from workflow import digest, require

from app import create_app
from app.store import key, read_bytes, version

FILE = "85d7c1a98a802fca224ef20f0da34da27b573888064690a4c6fd7008ffd4697c"
REF = "dcf9ae81e157c067a7a5dceb046630873eddc216af51058a1b2cef2cd3b089bb"


def fixture(v, expected):
    users = [v.lookup(login) for login in ("alex", "sam")]
    require(all(u and u["enabled"] for u in users), "Missing synthetic users")
    a, b = [u["user_id"] for u in users]
    matches = [
        x
        for x in v.query(v.d, "owner_id", a, "OwnerIndex")
        if x["title"] == "Continuity.txt"
    ]
    require(len(matches) == 1, "Expected one continuity fixture")
    doc = matches[0]["doc_id"]
    meta = v.get(v.d, key(doc))
    row = v.get(v.d, key(doc, version(1)))
    require(
        meta["owner_id"] == a
        and meta["current_version"] == meta["latest_version"] == 1
        and meta["size"] == row["size"] == 42
        and row["sha256"] == FILE
        and digest((row["object_key"] + "|" + row["version_id"]).encode()) == expected,
        "Fixture does not match T06",
    )
    return a, b, doc, meta, row, v.get(v.s, {"recipient_id": b, "doc_id": doc})


def current(v, expected=REF):
    a, b, doc, meta, row, grant = fixture(v, expected)
    require(
        meta["deleted"] and not grant,
        "Source no longer shows soft deletion and revoked grant",
    )
    return a, b, doc, meta, row, grant


def compare(live, restored, report, expected=REF):
    source = current(live, expected)
    a, b, doc, meta, row, grant = fixture(restored, expected)
    require(
        (a, b, doc) == source[:3] and row == source[4],
        "Restored version or accounts differ",
    )
    require(
        not meta["deleted"]
        and grant
        and grant["permission"] == "read"
        and grant["owner_id"] == a
        and grant["recipient_id"] == b,
        "Grant or restored metadata inconsistent",
    )
    require(
        {x["login"] for x in restored.recipients(a, doc)} == {"sam"},
        "Sharing index mismatch",
    )
    for uid in [a, b]:
        _, obj = restored.download(uid, doc, 1)
        require(digest(read_bytes(obj)) == FILE, "Restored content mismatch")
    report["fixture"] = dict(
        accounts=2,
        restored_visible=True,
        restored_grant="read",
        source_deleted=True,
        source_grant_absent=True,
        matching_owner_and_recipient_downloads=2,
        sha256=FILE,
        same_object_version=True,
    )
    return a, b, doc


def inventory(v, account, live=None):
    # Check every referenced object, even if the file was soft-deleted.
    docs = list(v.query(v.d, "owner_id", v.lookup("alex")["user_id"], "OwnerIndex"))
    require(1 <= len(docs) <= 20, "Unexpected synthetic collection size")
    count = size = 0
    for meta in docs:
        d = meta["doc_id"]
        if live is not None:
            current_meta = live.get(live.d, key(d))
            if meta["title"] == "Continuity.txt":
                require(
                    current_meta["revision"] == meta["revision"] + 1
                    and all(
                        current_meta[k] == value
                        for k, value in meta.items()
                        if k not in ("updated", "deleted", "revision")
                    ),
                    "Continuity metadata mismatch",
                )
            else:
                require(meta == current_meta, "Earlier document metadata changed")
        versions = list(v.query(v.d, "doc_id", d, versions=True))
        require(
            1 <= len(versions) <= 10
            and {int(x["number"]) for x in versions}
            == set(range(1, int(meta["latest_version"]) + 1))
            and 1 <= meta["current_version"] <= meta["latest_version"],
            "Metadata chain mismatch",
        )
        for row in versions:
            n = int(row["number"])
            if live is not None:
                require(
                    row == live.get(live.d, key(d, version(n))),
                    "Historical version row mismatch",
                )
            length = int(row["size"])
            if n == meta["current_version"]:
                require(
                    length == meta["size"] and row["filename"] == meta["filename"],
                    "Current version mismatch",
                )
            require(
                0 < length <= 10485760
                and size + length <= 32 * 1024**2
                and row["object_key"].startswith(f"documents/{d}/{n}/")
                and row["version_id"] not in (None, "null", ""),
                "Unexpected object scope",
            )
            args = dict(
                Bucket=v.bucket, Key=row["object_key"], VersionId=row["version_id"]
            )
            if account:
                args["ExpectedBucketOwner"] = account
            obj = v.s3.get_object(**args)
            with obj["Body"] as stream:
                raw = stream.read(length + 1)
            require(
                obj.get("VersionId") == row["version_id"]
                and len(raw) == length
                and digest(raw) == row["sha256"],
                "Historical S3 hash or version mismatch",
            )
            count += 1
            size += length
    if live is not None:
        require(
            {m["doc_id"] for m in docs}
            == {
                m["doc_id"]
                for m in live.query(
                    live.d, "owner_id", live.lookup("alex")["user_id"], "OwnerIndex"
                )
            },
            "Owner index incomplete",
        )
        for table, expected_count in [(v.d, len(docs) + count), (v.s, 1)]:
            response = v.db.scan(
                TableName=table, Select="COUNT", ConsistentRead=True, Limit=101
            )
            require(
                response["Count"] == expected_count
                and "LastEvaluatedKey" not in response,
                "Unexpected orphan rows or extra grants",
            )
    return dict(documents=len(docs), versions_verified=count, bytes_verified=size)


def dependencies(v, uid):
    """Local Flask request path, real reads, exceptions injected only in this process."""
    app = create_app(v, secrets.token_hex(32), local=True)
    app.logger.disabled = True
    client = app.test_client()
    with client.session_transaction() as session:
        session.update(uid=uid, issued=int(time.time()))

    def sample():
        health = client.get("/health")
        deps = client.get("/dependencies")
        return [health.status_code, deps.status_code]

    data = {
        "environment": "Flask test client using isolated tables, local exceptions",
        "order": ["health", "dependencies"],
        "before": sample(),
    }
    for name, client_obj, op in [
        ("s3", v.s3, "get_object"),
        ("dynamodb", v.db, "get_item"),
    ]:
        with patch.object(
            client_obj,
            op,
            side_effect=ClientError(
                {
                    "Error": {
                        "Code": "InternalError",
                        "Message": "controlled local failure",
                    }
                },
                op,
            ),
        ):
            data[name] = sample()
        data[name + "_recovered"] = sample()
    data["passed"] = all(
        data[k] == [200, 200] for k in ("before", "s3_recovered", "dynamodb_recovered")
    ) and all(data[k] == [200, 503] for k in ("s3", "dynamodb"))
    return data
