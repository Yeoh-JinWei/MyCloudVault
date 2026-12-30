"""Shared guard helpers for the MyCloudVault AWS session."""

import hashlib
from datetime import UTC, datetime

HOST = "app.mycloudvault.tech"
COOKIE = "__Host-cloudvault"


class Stop(Exception):
    pass


def require(condition, label):
    if not condition:
        raise Stop(label)


def now():
    return datetime.now(UTC).isoformat()


def digest(b):
    return hashlib.sha256(b).hexdigest()
