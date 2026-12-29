"""A bounded, single-origin client. The runner supplies the verified stack endpoint."""

import csv
import math
import re
import ssl
import threading
import time
from collections import Counter, deque
from http.cookies import SimpleCookie

import requests
from workflow import COOKIE, HOST, Forward, network, now, require


def login(talk, password):
    csrf = ""
    cookie = ""
    for step in (0, 1):
        headers = {"Cookie": COOKIE + "=" + cookie} if step else {}
        data = dict(csrf=csrf, login="alex", password=password) if step else None
        req = requests.Request(
            "POST" if step else "GET",
            "https://" + HOST + "/login",
            headers=headers,
            data=data,
        ).prepare()
        status, h, body, tls = talk(req)
        require(
            status == (303 if step else 200) and tls in ("TLSv1.2", "TLSv1.3"),
            "Demo login failed",
        )
        c = SimpleCookie(h["Set-Cookie"])[COOKIE]
        require(
            c["secure"]
            and c["httponly"]
            and c["path"] == "/"
            and not c["domain"]
            and c.value,
            "Session cookie settings",
        )
        cookie = c.value
        if not step:
            m = re.search(rb'name="csrf" value="([A-Za-z0-9_-]+)"', body)
            require(m, "No login form")
            csrf = m[1].decode()
    return cookie


def checked(status, body, ref):
    ref = ref if re.fullmatch("[0-9a-f]{12}", ref or "") else ""
    if status == 200 and not (
        ref and b"<h1>Documents</h1>" in body and b"Your workspace is ready" in body
    ):
        return -2, ref
    return status, ref


class Dashboard:
    def __init__(self, dns):
        self.talk = network(dns)
        self.dns = dns
        self.tls = ssl.create_default_context()
        self.local = threading.local()
        self.all = []
        self.cookie = ""
        self.lock = threading.Lock()
        self.sent = deque(maxlen=12)

    def close(self):
        for c in self.all:
            c.close()

    def __call__(self, deadline):
        c = getattr(self.local, "conn", None)
        if not c:
            c = Forward(self.dns, self.tls)
            c.timeout = 5
            self.local.conn = c
            self.all.append(c)
        try:
            with self.lock:
                t = time.monotonic()
                if t >= deadline or len(self.sent) == 12 and t - self.sent[0] < 1:
                    return -1, ""
                self.sent.append(t)
            c.request(
                "GET", "/", headers={"Host": HOST, "Cookie": COOKIE + "=" + self.cookie}
            )
            res = c.getresponse()
            body = res.read()
            return checked(res.status, body, res.getheader("X-Request-ID"))
        except Exception:
            c.close()
            return 0, ""


def stats(rows, duration):
    good = sorted(x[4] for x in rows if x[5] == 200)
    counts = Counter(x[5] for x in rows)

    def pct(q):
        return good[math.ceil(q * len(good)) - 1] if good else None

    return dict(
        slots=len(rows),
        success=len(good),
        missed=counts[-1],
        transport_errors=counts[0],
        invalid_page=counts[-2],
        statuses={str(k): v for k, v in counts.items()},
        failure_fraction=1 - len(good) / len(rows),
        duration_s=round(duration, 4),
        goodput_rps=round(len(good) / duration, 4),
        p50_ms=pct(0.5),
        p95_ms=pct(0.95),
        unique_success_ids=len({x[6] for x in rows if x[5] == 200}),
    )


def accepted(d):
    return (
        d["success"] > 0
        and d["success"] * 100 >= 99 * d["slots"]
        and d["p95_ms"] <= 1000
    )


def window(pool, get, rate, seconds, folder, key, guard, stop=lambda: False):
    require(rate in (1, 5, 8, 11) and 1 <= seconds <= 900, "Workload bound")
    guard()
    rows = []
    pending = deque()
    started = now()
    t0 = time.monotonic()

    def sample(i):
        begin = time.monotonic()
        due = t0 + i / rate
        end = due + 1 / rate
        status, ref = get(end) if begin < end else (-1, "")
        return [
            i,
            round(i / rate, 6),
            round(begin - t0, 6),
            round((begin - due) * 1000, 3),
            round((time.monotonic() - begin) * 1000, 3),
            status,
            ref,
        ]

    with (folder / (key + ".csv")).open("x", newline="", encoding="ascii") as f:
        w = csv.writer(f)
        w.writerow(
            "slot scheduled_s started_s lag_ms latency_ms status request_id".split()
        )

        def take():
            row = pending.popleft().result()
            rows.append(row)
            w.writerow(row)

        for i in range(rate * seconds):
            if i % rate == 0:
                guard()
                if i and stop():
                    break
                if len(rows) >= 30:
                    require(
                        sum(x[5] != 200 for x in rows[-30:]) < 6,
                        "Too many recent failures",
                    )
                if i % (rate * 10) == 0:
                    f.flush()
            time.sleep(max(0, t0 + i / rate - time.monotonic()))
            pending.append(pool.submit(sample, i))
            while pending and (pending[0].done() or len(pending) >= 24):
                take()
        while pending:
            take()
        time.sleep(max(0, t0 + len(rows) / rate - time.monotonic()))
    return dict(
        started_utc=started,
        ended_utc=now(),
        target_rps=rate,
        **stats(rows, time.monotonic() - t0),
    )
