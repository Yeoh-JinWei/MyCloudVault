"""Bounded functional checks using synthetic accounts. No automatic redirects or retries."""

import hashlib
import http.client
import json
import re
import socket
import ssl
import time
from datetime import UTC, datetime
from http.cookies import SimpleCookie
from urllib.parse import urlsplit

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

    def __init__(self, dns):
        super().__init__(HOST, timeout=10, context=ssl.create_default_context())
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
            else http.client.HTTPConnection(dns, 80, timeout=10)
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
                response.read(300000),
                tls,
            )
        finally:
            c.close()

    return talk


def workflow(talk, passwords, report, save):
    history = report["samples"] = []
    labels = {}
    cookies = {}
    tokens = {}

    def hit(name, user, path, status=200, fields=None, body=None, insecure=False):
        scheme = "http" if insecure else "https"
        headers = (
            {"Cookie": COOKIE + "=" + cookies[user]}
            if cookies.get(user) and not insecure
            else {}
        )
        data = None if fields is None else {"csrf": tokens.get(user, ""), **fields}
        files = (
            {"file": ("cloudvault-test.txt", body, "text/plain")}
            if body is not None
            else None
        )
        req = requests.Request(
            "POST" if fields is not None else "GET",
            scheme + "://" + HOST + path,
            headers=headers,
            data=data,
            files=files,
        ).prepare()
        start = time.monotonic()
        sample = {"utc": now(), "check": name, "expected": status, "status": 0}
        history.append(sample)
        try:
            result, h, out, tls = talk(req)
            sample.update(status=result, tls=tls)
            ref = h.get("X-Request-ID", "")
            if re.fullmatch("[a-f0-9]{12}", ref):
                sample["request_id"] = ref
        finally:
            sample["ms"] = round((time.monotonic() - start) * 1000, 2)
            save()
        require(result == status, "Unexpected response for " + name)
        if "Set-Cookie" in h:
            cookie = SimpleCookie(h["Set-Cookie"])[COOKIE]
            require(
                cookie["secure"]
                and cookie["httponly"]
                and cookie["samesite"].lower() == "lax"
                and cookie["path"] == "/"
                and not cookie["domain"],
                "cookie flags",
            )
            cookies[user] = cookie.value
        if not insecure:
            require(tls in ["TLSv1.2", "TLSv1.3"], "TLS version")
            require(h.get("X-Content-Type-Options") == "nosniff", "security headers")
        return out, h

    def form(html):
        match = re.search(rb'name="csrf" value="([A-Za-z0-9_-]+)"', html)
        require(match, "missing form token")
        return match[1].decode()

    _, h = hit("http_redirect", None, "/login", 301, insecure=True)
    dest = urlsplit(h.get("Location", ""))
    require(
        dest.scheme == "https" and dest.hostname == HOST and dest.port in (None, 443),
        "redirect target",
    )
    hit("anonymous_denied", None, "/diagnostics", 401)
    for u in ["alex", "sam"]:
        tokens[u] = form(hit("login_form", u, "/login")[0])
        hit("login", u, "/login", 303, {"login": u, "password": passwords[u]})
        tokens[u] = form(hit("authenticated_dashboard", u, "/")[0])
    a, b = "alex", "sam"
    hit("csrf_denied", a, "/logout", 403, {"csrf": "invalid"})
    for _ in range(16):
        r = json.loads(hit("routing", a, "/diagnostics")[0])
        node = r.get("node")
        require(
            isinstance(node, str) and re.fullmatch("[a-f0-9]{12}", node),
            "routing response",
        )
        labels.setdefault(node, chr(65 + len(labels)))
        history[-1]["node"] = labels[node]
        if len(labels) == 2 and sum(x["check"] == "routing" for x in history) >= 6:
            break
    report["distinct_processes"] = len(labels)
    dep = json.loads(hit("dependencies", a, "/dependencies")[0])
    require(dep.get("database") and dep.get("storage"), "dependency probe")
    content = [
        b"CloudVault original",
        b"CloudVault updated",
        b"CloudVault after restore",
    ]
    _, h = hit("upload_v1", a, "/upload", 303, {}, content[0])
    path = h.get("Location", "")
    require(re.fullmatch("/documents/[a-f0-9]{32}", path), "document route")
    doc = path.split("/")[-1]

    def verify_file(user, n):
        payload, headers = hit(
            "download_v" + str(n), user, path + "/download/" + str(n)
        )
        require(
            content[n - 1] == payload
            and headers.get("X-Checksum-SHA256") == digest(payload),
            "file checksum",
        )
        history[-1]["sha256"] = digest(payload)

    dl = path + "/download/1"
    hit("unshared_denied", b, dl, 404)
    hit("grant", a, path + "/share", 303, {"recipient": b})
    verify_file(b, 1)
    hit(
        "recipient_edit_denied", b, path + "/rename", 404, {"title": "denied", "rev": 1}
    )
    hit("upload_v2", a, "/upload", 303, {"doc": doc, "rev": 1}, content[1])
    verify_file(b, 2)
    hit("stale_revision", a, path + "/rename", 409, {"title": "stale", "rev": 1})
    hit("restore_v1", a, path + "/restore", 303, {"number": 1, "rev": 2})
    restored = hit("restored_pointer", a, path)[0]
    require(
        (path + "/download/1").encode() in restored.split(b"Version history")[0],
        "current version",
    )
    verify_file(a, 1)
    hit("upload_v3", a, "/upload", 303, {"doc": doc, "rev": 3}, content[2])
    verify_file(b, 3)
    verify_file(b, 2)
    hit("revoke", a, path + "/revoke", 303, {"recipient": b})
    hit("revoked_prior_denied", b, dl, 404)
    hit("revoked_current_denied", b, path + "/download/3", 404)
    hit("rename", a, path + "/rename", 303, {"rev": 4, "title": "Retrieval check"})
    for i in range(6):
        if b"Retrieval check" in hit("search", a, "/?q=retrieval&scope=mine")[0]:
            break
        time.sleep(1)
    else:
        raise Stop("search not visible")
    # Remove only the synthetic document just created by this test, preserving versions.
    hit("soft_delete_fixture", a, path + "/delete", 303, {"rev": 5, "confirm": "yes"})
    hit("owner_deleted_denied", a, dl, 404)
    for u in [a, b]:
        hit("logout", u, "/logout", 303, {})
        hit("logged_out_denied", u, "/diagnostics", 401)
    report["workflow_complete"] = True
    save()
    return doc
