"""Small concurrent HTTP test confined to a disposable loopback server."""

import io
import logging
import math
import re
import secrets
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode

import device
from edge_check import save_result
from PIL import Image
from werkzeug.serving import make_server


def run():
    logging.getLogger("werkzeug").disabled = True
    report = {
        "scope": "temporary SQLite + loopback HTTP",
        "started_utc": datetime.now(UTC).isoformat(),
        "stages": [],
    }
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "load.db"
        app = device.make(db)
        vault = sys.modules["explorer_device_app.disk"].DiskVault(db)
        passwd = secrets.token_urlsafe(24)
        uid = vault.create_user("loadcheck", "Check", passwd)
        b = io.BytesIO()
        Image.new("RGB", (240, 160), "#5742b7").save(b, "PNG")
        data = b.getvalue()
        d = vault.upload(uid, "load.png", data, "image/png")
        for n in range(9):
            vault.upload(uid, f"File {n}.txt", b"file", "text/plain")
        server = make_server("127.0.0.1", 0, app, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:

            def request(path, cookie="", body=None):
                with closing(
                    HTTPConnection("127.0.0.1", server.server_port, timeout=6)
                ) as con:
                    headers = {"Cookie": cookie}
                    if body is not None:
                        headers["Content-Type"] = "application/x-www-form-urlencoded"
                    con.request(
                        "GET" if body is None else "POST",
                        path,
                        body=body,
                        headers=headers,
                    )
                    with con.getresponse() as response:
                        return (
                            response.status,
                            response.getheader("Set-Cookie", "").split(";")[0],
                            response.read(),
                        )

            status, anon, html = request("/login")
            token = re.search(rb'name="csrf" value="([^"]+)"', html)[1].decode()
            status, session, _ = request(
                "/login",
                anon,
                urlencode(dict(login="loadcheck", password=passwd, csrf=token)),
            )
            if status != 303 or not session:
                raise RuntimeError("Local session failed")
            routes = [
                ("/", lambda r: b"<h1>Documents</h1>" in r),
                (f"/documents/{d}", lambda r: b"<h1>load.png</h1>" in r),
                (
                    f"/files/{d}/1/thumbnail",
                    lambda r: (
                        r.startswith(b"\x89PNG")
                        and Image.open(io.BytesIO(r)).size == (132, 88)
                    ),
                ),
                (f"/documents/{d}/download/1", lambda r: r == data),
            ]

            def hit(n):
                path, check = routes[n % len(routes)]
                start = time.perf_counter()
                try:
                    status, _, body = request(path, session)
                    passed = status == 200 and check(body)
                except Exception:
                    passed = False
                return (time.perf_counter() - start) * 1000, passed

            for workers, total in [(1, 24), (4, 48), (8, 80)]:
                start = time.perf_counter()
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    times = list(pool.map(hit, range(total)))
                elapsed = time.perf_counter() - start
                ordered = sorted(ms for ms, _ in times)
                errors = sum(not ok for _, ok in times)
                stage = dict(
                    clients=workers,
                    requests=total,
                    errors=errors,
                    p95_ms=round(ordered[math.ceil(total * 0.95) - 1], 2),
                    valid_per_second=round((total - errors) / elapsed, 2),
                )
                report["stages"].append(stage)
                print("Local HTTP", stage, flush=True)
                if errors:
                    break
            report["status"] = (
                "LOAD_LOCAL_PASSED"
                if len(report["stages"]) == 3
                and not any(s["errors"] for s in report["stages"])
                else "LOAD_LOCAL_FAILED"
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
            app.extensions["source_directory"].cleanup()
    return report


if __name__ == "__main__":
    try:
        report = run()
    except Exception as e:
        report = {"status": "LOAD_LOCAL_FAILED", "error": type(e).__name__}
    save_result(
        report,
        Path(__file__).resolve().parents[1] / "private" / "handover-load.json",
    )
    print(report["status"], "phase3/private/handover-load.json", flush=True)
    sys.exit(0 if report["status"] == "LOAD_LOCAL_PASSED" else 1)
