"""Loopback-only workload rehearsal. Start a throwaway service and record each offered slot."""

import csv
import json
import logging
import math
import secrets
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path

import requests
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import create_app  # noqa: E402
from app.local import demo  # noqa: E402


class Token(HTMLParser):
    token = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "input" and a.get("name") == "csrf":
            self.token = a["value"]


def summary(rows, duration):
    success = [r for r in rows if r["status"] == 200]
    latency = sorted(r["latency_ms"] for r in success)

    def p(f):
        return latency[math.ceil(len(latency) * f) - 1] if latency else None

    return dict(
        scope="Loopback, one threaded client pool, single-thread Werkzeug, Moto, no TLS or AWS",
        offered=len(rows),
        dispatched=sum(r["status"] != -1 for r in rows),
        successful=len(success),
        elapsed_s=round(duration, 3),
        successful_rps=round(len(success) / duration, 3),
        errors_pct=round(100 * (len(rows) - len(success)) / len(rows), 4),
        p50_ms=p(0.5),
        p95_ms=p(0.95),
        max_dispatch_delay_ms=max(r["lag_ms"] for r in rows),
    )


def run():
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    with demo(True) as (v, passwords), requests.Session() as session:
        app = create_app(v, secrets.token_hex(32), local=True)
        server = make_server("127.0.0.1", 0, app)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = "http://127.0.0.1:" + str(server.server_port)
        session.trust_env = False
        parser = Token()
        parser.feed(session.get(url + "/login", timeout=5).text)
        response = session.post(
            url + "/login",
            data={"login": "alex", "password": passwords["alex"], "csrf": parser.token},
            timeout=5,
        )
        if response.status_code != 200 or "Project milestones" not in response.text:
            raise RuntimeError("Login failed")
        cookies = session.cookies.get_dict()
        for _ in range(10):
            if session.get(url + "/", timeout=5).status_code != 200:
                raise RuntimeError("Warm-up failed")
            time.sleep(0.2)
        label = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        dest = ROOT / "private" / ("loopback-" + label)
        dest.mkdir(parents=True, exist_ok=False)
        start = time.monotonic()

        def sample(i):
            when = time.monotonic()
            lag = when - start - i / 5
            status = -1
            ref = ""
            if lag < 0.2:
                try:
                    with requests.Session() as client:
                        client.trust_env = False
                        r = client.get(
                            url + "/", cookies=cookies, timeout=4, allow_redirects=False
                        )
                        status = r.status_code
                        if status == 200 and "Project milestones" not in r.text:
                            status = -2
                        ref = r.headers.get("X-Request-ID", "")
                except requests.RequestException:
                    status = 0
            return dict(
                slot=i,
                scheduled_s=i / 5,
                started_s=round(when - start, 6),
                lag_ms=round(lag * 1000, 3),
                latency_ms=round((time.monotonic() - when) * 1000, 3),
                status=status,
                request_id=ref,
            )

        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = []
            for i in range(1500):
                time.sleep(max(0, start + i / 5 - time.monotonic()))
                futures.append(pool.submit(sample, i))
            rows = [f.result() for f in futures]
            time.sleep(max(0, start + 300 - time.monotonic()))
        result = summary(rows, time.monotonic() - start)
        server.shutdown()
        server.server_close()
        with (dest / "samples.csv").open("w", newline="", encoding="utf-8") as file:
            w = csv.DictWriter(file, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        (dest / "summary.json").write_text(
            json.dumps(result, indent=2), encoding="utf-8"
        )
        print(json.dumps(result))


if __name__ == "__main__":
    run()
