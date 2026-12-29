"""Synthetic application checks. Keep cookies, credentials and object keys in memory."""

import io
import json
import re
import time
from http.cookies import SimpleCookie
from pathlib import Path

import requests
from PIL import Image
from workflow import COOKIE, HOST, digest, now, require

LIMIT = 10485760
ORIGIN = "https://" + HOST


class Session:
    def __init__(self, talk, records):
        self.talk = talk
        self.records = records
        self.cookie = self.csrf = ""

    def hit(self, label, path, status=200, fields=None, file=None):
        data = {"csrf": self.csrf, **fields} if fields is not None else None
        req = requests.Request(
            "GET" if fields is None else "POST",
            ORIGIN + path,
            headers={"Cookie": COOKIE + "=" + self.cookie} if self.cookie else {},
            data=data,
            files={"file": file} if file else None,
        ).prepare()
        sample = dict(check=label, utc=now(), expected=status, status=0)
        self.records.append(sample)
        started = time.monotonic()
        actual, h, b, tls = self.talk(req)
        sample.update(
            status=actual, ms=round(1000 * (time.monotonic() - started), 2), tls=tls
        )
        ref = h.get("X-Request-ID", "")
        if re.fullmatch("[a-f0-9]{12}", ref):
            sample["ref"] = ref
        require(
            actual == status and tls in ("TLSv1.2", "TLSv1.3") and "ref" in sample,
            "Unexpected result for " + label,
        )
        if h.get("Set-Cookie"):
            c = SimpleCookie(h["Set-Cookie"])[COOKIE]
            require(
                c["secure"]
                and c["httponly"]
                and c["samesite"].lower() == "lax"
                and not c["domain"]
                and c["path"] == "/",
                "Session flags",
            )
            self.cookie = c.value
        if h.get("Content-Type", "").startswith("text/html"):
            m = re.search(rb'name="csrf" value="([A-Za-z0-9_-]+)"', b)
            if m:
                self.csrf = m[1].decode()
        return b, h

    def login(self, user, pw, expected=303, label="login"):
        self.hit("form", "/login")
        self.hit(label, "/login", expected, {"login": user, "password": pw[user]})
        if expected == 303:
            self.hit("session", "/")
        return self

    def upload(self, name, body, code, label):
        _, h = self.hit(
            label, "/upload", code, {}, (name, body, "application/octet-stream")
        )
        self.records[-1]["bytes"] = len(body)
        if code == 303:
            path = h.get("Location", "")
            require(
                re.fullmatch("/documents/[a-f0-9]{32}", path),
                "Unrecognised upload route",
            )
            return path

    def check(self, path, body, label):
        b, h = self.hit(label, path + "/download/1")
        require(b == body and h.get("X-Checksum-SHA256") == digest(b), "File mismatch")
        self.records[-1]["sha256"] = digest(b)

    def hide(self, path):
        self.hit(
            "hide_new_fixture", path + "/delete", 303, {"rev": 1, "confirm": "yes"}
        )
        self.hit("hidden_denied", path + "/download/1", 404)

    def nodes(self):
        nodes = set()
        for i in range(20):
            b, _ = self.hit("routing", "/diagnostics")
            node = json.loads(b)["node"]
            require(re.fullmatch("[0-9a-f]{12}", node), "Node format")
            from hashlib import sha256

            self.records[-1]["process"] = sha256(node.encode()).hexdigest()[:10]
            nodes.add(node)
            if len(nodes) == 2 and i >= 5:
                break
        return nodes


def files(a):
    a.upload("unsupported.xyz", b"plain", 400, "extension")
    a.upload("wrong.png", b"plain", 400, "content")
    a.upload("empty.txt", b"", 400, "empty")
    a.upload("large.txt", b"x" * (LIMIT + 1), 413, "over_10_MiB")
    for ext, kind in [("txt", None), ("pdf", "PDF"), ("jpg", "JPEG"), ("png", "PNG")]:
        if kind:
            stream = io.BytesIO()
            Image.new("RGB", (40, 40), "#6453c4").save(stream, format=kind)
            data = stream.getvalue()
        else:
            data = b"x" * LIMIT
        name = "Boundary." + ext
        path = a.upload(name, data, 303, "valid_" + ext)
        a.check(path, data, "round_trip_" + ext)
        a.hide(path)


def fixture(a, b):
    body = b"CloudVault acknowledged continuity fixture"
    path = a.upload("Continuity.txt", body, 303, "write_fixture")
    b.hit("before_grant", path + "/download/1", 404)
    a.hit("grant", path + "/share", 303, {"recipient": "sam"})
    a.hit("invalid_csrf", "/logout", 403, {"csrf": "not-a-token"})
    b.hit(
        "recipient_edit_denied", path + "/rename", 404, {"rev": 1, "title": "blocked"}
    )
    verify(a, b, path, body)
    return path, body


def verify(a, b, path, body):
    a.check(path, body, "owner_read")
    b.check(path, body, "recipient_read")
    for _i in range(6):
        if b"Continuity.txt" in a.hit("listing", "/")[0]:
            return
        time.sleep(1)
    require(False, "Missing dashboard fixture")


def retire(a, b, path):
    a.hit("revoke", path + "/revoke", 303, {"recipient": "sam"})
    b.hit("after_revoke", path + "/download/1", 404)
    a.hide(path)


def browser(dns, a, b, path, folder, results, executable=None, ip=None):
    """Fresh browser context, only synthetic sessions, certificate verification on."""
    import ipaddress
    import socket

    from playwright.sync_api import sync_playwright

    if not ip:
        ip = socket.gethostbyname(dns)
        require(ipaddress.IPv4Address(ip).is_global, "ALB address")
    folder = Path(folder)
    folder.mkdir(exist_ok=False)
    with sync_playwright() as p:
        opts = {"executable_path": executable} if executable else {"channel": "msedge"}
        driver = p.chromium.launch(
            **opts,
            headless=True,
            timeout=20000,
            args=[
                "--no-proxy-server",
                "--host-resolver-rules=MAP " + HOST + " " + ip,
                "--disable-background-networking",
            ],
        )
        try:
            for user, s in [("owner", a), ("recipient", b)]:
                ctx = driver.new_context(
                    viewport={"width": 1366, "height": 900}, service_workers="block"
                )
                ctx.route(
                    "**/*",
                    lambda route: (
                        route.continue_()
                        if route.request.url.startswith(ORIGIN + "/")
                        and route.request.method == "GET"
                        else route.abort()
                    ),
                )
                ctx.add_cookies(
                    [
                        dict(
                            name=COOKIE,
                            value=s.cookie,
                            domain=HOST,
                            path="/",
                            secure=True,
                            httpOnly=True,
                            sameSite="Lax",
                        )
                    ]
                )
                page = ctx.new_page()
                page.set_default_timeout(15000)
                for part, route in [("dashboard", "/"), ("detail", path)]:
                    response = page.goto(ORIGIN + route, wait_until="load")
                    require(
                        response.status == 200
                        and "Continuity.txt" in page.inner_text("body")
                        and page.evaluate("document.styleSheets.length > 0"),
                        "Screenshot content",
                    )
                    name = user + "-" + part + ".png"
                    raw = page.screenshot(path=str(folder / name), full_page=True)
                    results.append(dict(file=name, utc=now(), sha256=digest(raw)))
                ctx.close()
        finally:
            driver.close()


def throttle(talk, pw, records):
    # Single bounded check with the correct synthetic account secret only.
    time.sleep(62 - (time.time() % 60))
    minute = int(time.time() // 60)
    for i in range(7):
        require(int(time.time() // 60) == minute, "Minute changed")
        Session(talk, records).login("alex", pw, 303 if i < 6 else 429, "known_limit")
    require(int(time.time() // 60) == minute, "Minute changed")


def log_match(logs, records, start, nodes):
    refs = {
        x["ref"]: x["status"]
        for x in records
        if x["check"] == "known_limit" and "ref" in x
    }
    observed = {}
    for _ in range(5):
        time.sleep(5)
        for page in logs.get_paginator("filter_log_events").paginate(
            logGroupName="/cloudvault/app",
            startTime=int(start * 1000),
            filterPattern='"login"',
            PaginationConfig={"MaxItems": 200},
        ):
            for e in page["events"]:
                m = re.fullmatch(
                    r"request ([a-f0-9]{12}) login (303|429)", e["message"]
                )
                name = e["logStreamName"].removeprefix("app-")
                if m and name in nodes and refs.get(m[1]) == int(m[2]):
                    observed[m[1]] = name
        if len(observed) == 7:
            break
    return dict(
        matched=len(observed),
        accepted_by_process=[
            sum(n == node and refs[k] == 303 for k, n in observed.items())
            for node in sorted(nodes)
        ],
        rejected=sum(refs[k] == 429 for k in observed),
    )
