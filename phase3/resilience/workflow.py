"""Bounded functional checks using synthetic accounts. No automatic redirects or retries."""

import hashlib
import http.client
import re
import socket
import ssl
from datetime import UTC, datetime

import requests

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


class Forward(http.client.HTTPSConnection):
    """Verify the real certificate and SNI, routing only to this stack's ALB."""

    def __init__(self, dns, context=None):
        super().__init__(
            HOST, timeout=45, context=context or ssl.create_default_context()
        )
        self.dns = dns

    def connect(self):
        raw = socket.create_connection((self.dns, 443), timeout=self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=HOST)


def network(dns):
    require(
        re.fullmatch(r"[a-zA-Z0-9-]+\.ap-southeast-2\.elb\.amazonaws\.com", dns),
        "unexpected ALB domain",
    )

    def talk(req):
        c = (
            Forward(dns)
            if req.url.startswith("https:")
            else http.client.HTTPConnection(dns, 80, timeout=45)
        )
        try:
            c.connect()
            tls = c.sock.version() if isinstance(c, Forward) else ""
            c.request(
                req.method,
                req.path_url,
                req.body,
                dict(req.headers, Host=HOST, Connection="close"),
            )
            response = c.getresponse()
            return (
                response.status,
                requests.structures.CaseInsensitiveDict(response.getheaders()),
                response.read(11 * 1024**2),
                tls,
            )
        finally:
            c.close()

    return talk
