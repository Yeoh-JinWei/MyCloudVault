"""Data access for CloudVault. Only the provisioning tool can create accounts."""

import base64
import hashlib
import secrets
import time
import unicodedata
import uuid
from datetime import UTC, datetime

from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import BotoCoreError, ClientError

IO_ERRORS = (BotoCoreError, ClientError, TimeoutError, ConnectionError)


class Problem(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def enc(item):
    return {k: TypeSerializer().serialize(v) for k, v in item.items()}


def dec(item):
    return (
        {k: TypeDeserializer().deserialize(v) for k, v in item.items()}
        if item
        else None
    )


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def key(d, sk="META"):
    return {"doc_id": d, "sk": sk}


def version(n):
    return f"VERSION#{int(n):06d}"


def conflict():
    return Problem(
        "This document changed. Refresh and check its history before trying again.", 409
    )


def denied():
    return Problem("This document is unavailable or you no longer have access.", 404)


def check(condition):
    if not condition:
        raise denied()


def read_bytes(obj):
    stream = obj["Body"]
    try:
        return stream.read()
    finally:
        stream.close()


class Vault:
    def __init__(
        self,
        session,
        bucket,
        region="ap-southeast-2",
        prefix="cloudvault-",
        page_size=25,
    ):
        from botocore.config import Config

        cfg = Config(
            connect_timeout=3,
            read_timeout=12,
            retries={"mode": "standard", "total_max_attempts": 2},
        )
        self.db = session.client("dynamodb", region_name=region, config=cfg)
        self.s3 = session.client("s3", region_name=region, config=cfg)
        self.bucket = bucket
        self.u, self.d, self.s = [prefix + n for n in ("users", "documents", "shares")]
        self.page_size = page_size

    def get(self, table, k):
        return dec(
            self.db.get_item(TableName=table, Key=enc(k), ConsistentRead=True).get(
                "Item"
            )
        )

    def user(self, uid):
        return self.get(self.u, {"user_id": uid})

    def lookup(self, login):
        mapping = self.user("LOGIN#" + login.strip().casefold())
        return self.user(mapping["uid"]) if mapping else None

    def provision(self, login, name, password):
        from werkzeug.security import generate_password_hash

        uid = str(uuid.uuid4())
        login = login.strip().casefold()
        rows = [
            {
                "user_id": uid,
                "name": name,
                "login": login,
                "enabled": True,
                "password_hash": generate_password_hash(password, method="scrypt"),
            },
            {"user_id": "LOGIN#" + login, "uid": uid},
        ]
        self.db.transact_write_items(
            TransactItems=[
                {
                    "Put": {
                        "TableName": self.u,
                        "Item": enc(r),
                        "ConditionExpression": "attribute_not_exists(user_id)",
                    }
                }
                for r in rows
            ]
        )
        return uid

    def reserve_login(self, uid):
        # Atomic per-account allowance across servers. A fresh minute replaces the counter.
        minute = int(time.time() // 60)
        k = enc({"user_id": "THROTTLE#" + uid})
        for cond, update in [
            ("attribute_not_exists(#w) OR #w < :m", "SET #w=:m, #n=:one"),
            ("#w=:m AND #n < :max", "SET #n=#n+:one"),
        ]:
            vals = {":m": minute, ":one": 1}
            if ":max" in cond:
                vals[":max"] = 6
            try:
                self.db.update_item(
                    TableName=self.u,
                    Key=k,
                    ConditionExpression=cond,
                    UpdateExpression=update,
                    ExpressionAttributeNames={"#w": "window_min", "#n": "attempts"},
                    ExpressionAttributeValues=enc(vals),
                    ReturnValues="NONE",
                )
                return True
            except ClientError as e:
                if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                    raise
        return False

    def query(self, table, pk, value, index=None, versions=False):
        opts = {
            "TableName": table,
            "KeyConditionExpression": "#pk=:pk",
            "ExpressionAttributeNames": {"#pk": pk},
            "ExpressionAttributeValues": enc({":pk": value}),
            "Limit": self.page_size,
        }
        if index:
            opts.update(IndexName=index)
        else:
            opts.update(ConsistentRead=True)
        if versions:
            opts["KeyConditionExpression"] += " AND begins_with(sk,:v)"
            opts["ExpressionAttributeValues"].update(enc({":v": "VERSION#"}))
            opts["ScanIndexForward"] = False
        while True:
            page = self.db.query(**opts)
            for row in page["Items"]:
                yield dec(row)
            if not page.get("LastEvaluatedKey"):
                break
            opts["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def meta(self, uid, d, owner=False):
        if owner:
            m = self.get(self.d, key(d))
            check(m and m["owner_id"] == uid and not m["deleted"])
        else:
            gets = [
                {"Get": {"TableName": t, "Key": enc(k)}}
                for t, k in [
                    (self.d, key(d)),
                    (self.s, {"recipient_id": uid, "doc_id": d}),
                ]
            ]
            m, grant = [
                dec(r.get("Item"))
                for r in self.db.transact_get_items(TransactItems=gets)["Responses"]
            ]
            check(
                m
                and not m["deleted"]
                and (
                    uid == m["owner_id"]
                    or (
                        grant
                        and grant["permission"] == "read"
                        and grant["owner_id"] == m["owner_id"]
                    )
                )
            )
        return m

    def listing(self, uid, scope, search):
        candidates = []
        if scope != "shared":
            candidates.extend(
                (r["doc_id"], True)
                for r in self.query(self.d, "owner_id", uid, "OwnerIndex")
            )
        if scope != "mine":
            candidates.extend(
                (r["doc_id"], False) for r in self.query(self.s, "recipient_id", uid)
            )
        items = {}
        for d, own in candidates:
            try:
                m = self.meta(uid, d, owner=own)
            except Problem:
                continue
            if (
                unicodedata.normalize("NFC", search.strip()).casefold()
                in unicodedata.normalize(
                    "NFC", m["title"] + " " + m["filename"]
                ).casefold()
            ):
                items[d] = m
        return sorted(
            items.values(), key=lambda r: (r["updated"], r["doc_id"]), reverse=True
        )

    def recipients(self, uid, d):
        self.meta(uid, d, True)
        for candidate in self.query(self.s, "doc_id", d, "ShareDocIndex"):
            rid = candidate["recipient_id"]
            grant = self.get(self.s, {"recipient_id": rid, "doc_id": d})
            if grant and grant["owner_id"] == uid:
                u = self.user(rid)
                if u:
                    yield {"name": u["name"], "login": u["login"]}

    def share(self, uid, d, login, revoke=False):
        self.meta(uid, d, True)
        u = self.lookup(login)
        if not u or u["user_id"] == uid or not (u["enabled"] or revoke):
            raise Problem("Choose another active workspace account.")
        k = {"recipient_id": u["user_id"], "doc_id": d}
        action = (
            {"Delete": {"TableName": self.s, "Key": enc(k)}}
            if revoke
            else {
                "Put": {
                    "TableName": self.s,
                    "Item": enc(
                        dict(k, owner_id=uid, granted_at=now(), permission="read")
                    ),
                }
            }
        )
        self.transact(
            [
                {
                    "ConditionCheck": {
                        "TableName": self.d,
                        "Key": enc(key(d)),
                        "ConditionExpression": "owner_id=:u AND deleted=:f",
                        "ExpressionAttributeValues": enc({":u": uid, ":f": False}),
                    }
                },
                action,
            ]
        )

    def transact(self, items, token=None):
        try:
            self.db.transact_write_items(
                TransactItems=items, ClientRequestToken=token or uuid.uuid4().hex
            )
        except ClientError as e:
            if e.response["Error"]["Code"] == "TransactionCanceledException" and any(
                x.get("Code") in ("ConditionalCheckFailed", "TransactionConflict")
                for x in e.response.get("CancellationReasons", [])
            ):
                raise conflict() from e
            raise

    def replace_meta(self, uid, m, rev, **changes):
        if m["revision"] != rev:
            raise conflict()
        return {
            "Put": {
                "TableName": self.d,
                "Item": enc(dict(m, **changes, revision=rev + 1, updated=now())),
                "ConditionExpression": "owner_id=:uid AND revision=:r AND deleted=:f",
                "ExpressionAttributeValues": enc({":uid": uid, ":r": rev, ":f": False}),
            }
        }

    def edit(self, uid, d, rev, title=None, delete=False, restore=None):
        m = self.meta(uid, d, True)
        if restore is not None:
            v, obj = self.download(uid, d, restore)
            if hashlib.sha256(read_bytes(obj)).hexdigest() != v["sha256"]:
                raise Problem("Checksum mismatch. Nothing was restored.", 502)
            changes = {
                "current_version": restore,
                "filename": v["filename"],
                "size": v["size"],
            }
        elif delete:
            changes = {"deleted": True}
        elif title:
            changes = {"title": title}
        else:
            raise Problem("Enter a title.")
        self.transact([self.replace_meta(uid, m, rev, **changes)])

    def stage(self, k, data, mime, digest):
        args = {"Bucket": self.bucket, "Key": k}
        try:
            result = self.s3.put_object(
                **args,
                Body=data,
                ContentType=mime,
                IfNoneMatch="*",
                ChecksumSHA256=base64.b64encode(bytes.fromhex(digest)).decode(),
                ServerSideEncryption="AES256",
            )
        except IO_ERRORS as e:
            # Unique key per operation. A lost response may mask a successful PUT.
            result = self.s3.get_object(**args)
            if hashlib.sha256(read_bytes(result)).hexdigest() != digest:
                raise conflict() from e
        vid = result.get("VersionId")
        if not vid or vid == "null":
            raise Problem("Versioned storage is unavailable.", 503)
        return vid

    def upload(self, uid, filename, data, mime, d=None, rev=None):
        stamp = now()
        if d:
            m = self.meta(uid, d, True)
            if rev != m["revision"]:
                raise conflict()
            n = int(m["latest_version"]) + 1
            op = self.replace_meta(
                uid,
                m,
                rev,
                current_version=n,
                latest_version=n,
                filename=filename,
                size=len(data),
            )
        else:
            d = uuid.uuid4().hex
            n = 1
            m = dict(
                key(d),
                owner_id=uid,
                owner_sort=stamp + "#" + d,
                title=filename,
                filename=filename,
                size=len(data),
                revision=1,
                current_version=1,
                latest_version=1,
                deleted=False,
                created=stamp,
                updated=stamp,
            )
            op = {
                "Put": {
                    "TableName": self.d,
                    "Item": enc(m),
                    "ConditionExpression": "attribute_not_exists(doc_id)",
                }
            }
        token = secrets.token_hex(16)
        k = f"documents/{d}/{n}/{token}"
        digest = hashlib.sha256(data).hexdigest()
        vid = self.stage(k, data, mime, digest)
        vk = key(d, version(n))
        v = dict(
            vk,
            number=n,
            object_key=k,
            version_id=vid,
            sha256=digest,
            size=len(data),
            mime=mime,
            operation_id=token,
            filename=filename,
            created=stamp,
        )
        batch = [
            op,
            {
                "Put": {
                    "TableName": self.d,
                    "Item": enc(v),
                    "ConditionExpression": "attribute_not_exists(doc_id)",
                }
            },
        ]
        for attempt in range(2):
            try:
                self.transact(batch, token)
                return d
            except (Problem, *IO_ERRORS) as e:
                current = self.get(self.d, key(d))
                saved = self.get(self.d, vk)
                if (
                    saved
                    and saved["operation_id"] == token
                    and saved["version_id"] == vid
                    and current
                    and current["owner_id"] == uid
                    and current["latest_version"] >= n
                ):
                    return d
                if saved or isinstance(e, Problem):
                    raise conflict() from e
                if attempt:
                    raise Problem(
                        "Upload outcome uncertain. Check history before retrying.", 503
                    ) from e
        # Never purge S3 from the runtime. Reconcile orphans separately with writes paused.

    def download(self, uid, d, n):
        self.meta(uid, d)
        v = self.get(self.d, key(d, version(n)))
        check(v)
        obj = self.s3.get_object(
            Bucket=self.bucket, Key=v["object_key"], VersionId=v["version_id"]
        )
        if obj.get("VersionId") != v["version_id"] or obj["ContentLength"] != v["size"]:
            obj["Body"].close()
            raise Problem("The stored version does not match its record.", 502)
        return v, obj
