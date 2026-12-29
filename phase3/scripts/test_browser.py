# ruff: noqa: E402
import logging
import os
import secrets
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
(ROOT / "private").mkdir(exist_ok=True)
sys.path.insert(0, str(ROOT))
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

from app import create_app
from app.local import demo

logging.getLogger("werkzeug").setLevel(logging.ERROR)
with demo(True) as (v, creds), sync_playwright() as p:
    app = create_app(v, secrets.token_hex(32), local=True)
    server = make_server("127.0.0.1", 0, app)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = "http://127.0.0.1:" + str(server.server_port)
    b = p.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN") or None)

    def snap(a, name):
        for size in [1280, 390]:
            a.set_viewport_size({"width": size, "height": 850})
            a.screenshot(path=ROOT / "private" / f"{name}{size}.png", full_page=True)
            assert a.evaluate("document.documentElement.scrollWidth<=innerWidth"), (
                size,
                name,
            )
        print("OK", name, flush=True)

    def login(u):
        a = b.new_page()
        a.set_default_timeout(4000)
        a.goto(url)
        if u == "alex":
            snap(a, "login")
        a.fill("#login", u)
        a.fill("#password", creds[u])
        a.locator("button.primary").click()
        assert a.locator("h1").inner_text() == "Documents"
        return a

    a = login("alex")
    s = login("sam")
    snap(a, "dashboard")
    a.locator("button[popovertarget=new].primary").click()
    a.set_input_files(
        "#file",
        {"name": "Field report.txt", "mimeType": "text/plain", "buffer": b"April"},
    )
    a.locator("#new .primary").click()
    path = a.url
    snap(a, "detail")
    assert s.goto(path).status == 404
    a.fill("#recipient", "sam")
    a.get_by_role("button", name="Share", exact=True).click()
    assert s.goto(path).status == 200
    with s.expect_download() as info:
        s.locator(".heading .primary").click()
    assert info.value.path().read_bytes() == b"April"
    snap(s, "recipient")
    a.get_by_role("button", name="Revoke").click()
    assert s.goto(path + "/download/1").status == 404
    a.get_by_text("Upload new version").click()
    a.set_input_files(
        "#file", {"name": "Draft 2.txt", "mimeType": "text/plain", "buffer": b"May"}
    )
    a.get_by_text("Save new version").click()
    a.get_by_text("Restore version 1").click()
    assert "checksum verified" in a.inner_text("body")
    a.fill("#title", "June review")
    a.get_by_text("Save title").click()
    a.goto(url)
    a.fill("input[type=search]", "June")
    a.locator("button[aria-label=Search]").click()
    assert a.locator(".row").count() == 1
    a.locator(".row").click()
    a.get_by_text("Remove document").click()
    a.check("input[type=checkbox]")
    a.get_by_text("Confirm removal").click()
    assert a.goto(path).status == 404
    a.get_by_text("Sign out").click()
    assert a.url.endswith("/login")
    print(
        "OK upload, denial, share, exact bytes, revoke, version, restore, rename, search, delete, logout"
    )
    b.close()
    server.shutdown()
