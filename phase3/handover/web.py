"""Bounded browser checks. Credentials stay inside the temporary Edge contexts."""

import ipaddress
import re
import secrets
import socket
import time

from workflow import HOST, Stop, now, require

ORIGIN = "https://" + HOST


def check_edge():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True, timeout=20000)
        b.close()


def destination(dns):
    require(
        re.fullmatch(r"[a-zA-Z0-9-]+\.ap-southeast-2\.elb\.amazonaws\.com", dns),
        "Unexpected ALB hostname",
    )
    ip = ipaddress.IPv4Address(socket.gethostbyname(dns))
    require(ip.is_global, "ALB must use a public IPv4")
    return str(ip)


def page(b, width=1366):
    options = (
        {"no_viewport": True}
        if width is None
        else {"viewport": {"width": width, "height": 850}}
    )
    ctx = b.new_context(service_workers="block", **options)
    ctx.route(
        "**/*",
        lambda r: (
            r.continue_() if r.request.url.startswith(ORIGIN + "/") else r.abort()
        ),
    )
    p = ctx.new_page()
    p.set_default_timeout(15000)
    return p


def category(url):
    # Only return constants. Identifiers and query strings must stay out of reports.
    path = url[len(ORIGIN) :].split("?", 1)[0].split("#", 1)[0]
    fixed = {
        "/": "dashboard",
        "/login": "login",
        "/join": "join",
        "/logout": "logout",
        "/upload": "upload",
        "/batch-upload": "batch upload",
        "/bin": "bin",
        "/archive": "archive",
    }
    if path in fixed:
        return fixed[path]
    if path.startswith("/static/"):
        return "static"
    match = re.fullmatch(r"/files/[a-f0-9]{32}/[0-9]+/(thumbnail|preview|verify)", path)
    if match:
        return match[1]
    if re.fullmatch(r"/documents/[a-f0-9]{32}/download/[0-9]+", path):
        return "download"
    if path.startswith("/documents/"):
        return "document"
    if path.startswith("/bin/"):
        return "bin"
    return "other"


def watch_errors(p, report, role="local"):
    totals = report.setdefault("browser_errors", {"script": 0, "http_5xx": {}})
    entries = report.setdefault("browser_incidents", [])

    def record(kind, **details):
        if len(entries) < 30:
            entries.append(
                dict(
                    at_utc=now(),
                    kind=kind,
                    context=role,
                    phase="interactive"
                    if report.get("interactive")
                    else "registration"
                    if role in ("new", "fallback")
                    else "workflow",
                    checks_completed=len(report.get("checks", [])),
                    **details,
                )
            )

    def response(r):
        if r.url.startswith(ORIGIN + "/") and 500 <= r.status < 600:
            code = str(r.status)
            counts = totals["http_5xx"]
            counts[code] = counts.get(code, 0) + 1
            # Count the failure even if optional metadata is unavailable.
            details = dict(
                status=r.status,
                route=category(r.url),
                method="other",
                resource="other",
                server="unknown",
            )
            try:
                req = r.request
                if req.method in ("GET", "POST", "HEAD"):
                    details["method"] = req.method
                if req.resource_type in (
                    "document",
                    "image",
                    "stylesheet",
                    "script",
                    "fetch",
                    "xhr",
                    "media",
                    "font",
                ):
                    details["resource"] = req.resource_type
                headers = r.headers
                if isinstance(headers, dict):
                    server = headers.get("server", "").lower()
                    if server.startswith("awselb/"):
                        details["server"] = "awselb"
                    elif server.startswith("gunicorn"):
                        details["server"] = "gunicorn"
                    ref = headers.get("x-request-id", "")
                    if re.fullmatch("[a-f0-9]{12}", ref):
                        details["app_ref"] = ref
            except Exception:
                details["metadata_incomplete"] = True
            record("http", **details)

    def error(exc):
        totals["script"] += 1
        record("script")

    p.on("response", response)
    p.on("pageerror", error)


def verify_browser(report):
    totals = report["browser_errors"]
    require(
        not totals["script"] and not totals["http_5xx"],
        "Edge recorded %d script errors and %d HTTP 5xx responses. See browser_incidents."
        % (totals["script"], sum(totals["http_5xx"].values())),
    )


def single_read_failure(report):
    incidents = report.get("browser_incidents", [])
    return (
        report.get("browser_errors") == {"script": 0, "http_5xx": {"502": 1}}
        and len(incidents) == 1
        and incidents[0].get("status") == 502
        and incidents[0].get("method") == "GET"
        and incidents[0].get("phase") == "workflow"
    )


def handover_check(j, report, say, save):
    # Never retry the failed operation. Only re-read a verified account's dashboard.
    degraded = single_read_failure(report)
    if degraded:
        require(
            report.get("registration") == "REGISTERED_AND_SIGNED_IN",
            "Single 502 and no verified registration",
        )
    else:
        verify_browser(report)
    samples = report["dashboard_probes"] = []
    for delay in (0, 3200):
        if delay:
            j.wait_for_timeout(delay)
        r = j.goto(ORIGIN + "/")
        samples.append(
            {"at_utc": now(), "delay_ms": delay, "status": r.status if r else None}
        )
        save()
        require(
            r
            and r.status == 200
            and j.url == ORIGIN + "/"
            and j.locator("h1").inner_text() == "Documents"
            and j.locator(".user").count() == 1,
            "Dashboard recheck failed",
        )
        if degraded:
            require(
                single_read_failure(report),
                "Further browser errors during dashboard recheck",
            )
        else:
            verify_browser(report)
    if degraded:
        report["handover_after_502"] = True
        say(
            "One GET returned HTTP 502. Both dashboard reads passed. You can use Edge, but this run remains INCOMPLETE."
        )
    save()


def layout(p, native=False):
    # Use the content width (excluding the OS scrollbar) for centring.
    metrics = p.evaluate("""() => {
      const root=document.documentElement, main=document.querySelector("main").getBoundingClientRect(),
        bar=document.querySelector(".bar").getBoundingClientRect();
      return {width:innerWidth, outer:outerWidth, client:root.clientWidth,
        overflow:root.scrollWidth-root.clientWidth,
        offset:Math.abs(main.left+main.right-root.clientWidth),
        headerGap:Math.abs(main.left-bar.left)+Math.abs(main.right-bar.right)};
    }""")
    require(
        metrics["overflow"] <= 1
        and metrics["offset"] <= 3
        and metrics["headerGap"] <= 3,
        "Dashboard overflow or alignment error",
    )
    if native:
        require(p.viewport_size is None, "Fixed browser size during interactive use")
        require(
            metrics["outer"] - metrics["width"] < 150,
            "Edge display is narrower than the window",
        )
    return metrics


def verify_pair(page, tag, paths, payloads):
    """Only edit a new empty folder and the two unique documents from this trial."""
    import zipfile

    name = tag + " folder"
    query = ORIGIN + "/?q=" + tag
    page.goto(query)

    def check_pair():
        for _ in range(6):
            if page.locator(".entry").count() == 2:
                break
            page.wait_for_timeout(700)
            page.reload()
        actual = {
            ORIGIN + a.get_attribute("href") for a in page.locator(".entry .row").all()
        }
        require(
            actual == paths and page.locator(".entry").count() == 2,
            "Unexpected selection in two-file check",
        )

    check_pair()
    page.get_by_role("button", name="New folder", exact=True).click()
    page.fill("#folder-name", name)
    page.get_by_role("button", name="Create folder", exact=True).click()
    page.locator(".crumb").get_by_text(name, exact=True).wait_for()
    destination = page.url
    require(
        re.fullmatch(re.escape(ORIGIN) + r"/\?folder=[a-f0-9]{24}", destination)
        and page.locator(".entry").count() == 0,
        "Expected a new empty test folder",
    )
    page.goto(query)
    check_pair()
    page.locator("#all-files").check()
    require(
        page.locator(".entry input:checked").count() == 2, "Both files must be selected"
    )
    page.locator(".entry .row").first.click(button="right")
    menu = page.locator("#file-menu")
    menu.get_by_text("2 files selected", exact=True).wait_for()
    require(
        all(
            not menu.locator(f'[data-command="{key}"]').is_visible()
            for key in ("delete", "rename", "open", "properties", "versions")
        ),
        "Single-file commands must stay hidden for a group",
    )
    menu.locator('[data-command="move"]').click()
    page.locator("#destination").select_option(label=name)
    require(page.locator("#move-items input").count() == 2, "Move dialog lost an item")
    page.locator("#action-submit").click()
    page.wait_for_url(destination)
    check_pair()
    page.locator("#all-files").check()
    with page.expect_download() as download:
        page.locator(".zip").click()
    with zipfile.ZipFile(download.value.path()) as archive:
        require(
            len(archive.infolist()) == 2
            and {archive.read(i) for i in archive.infolist()} == payloads,
            "Batch archive mismatch",
        )
    page.locator(".entry .row").first.drag_to(
        page.locator('.crumb [data-location="root"]')
    )
    page.wait_for_url(ORIGIN + "/?folder=root")
    page.goto(ORIGIN + "/?folder=root&q=" + tag)
    check_pair()
    page.goto(destination)
    require(
        page.url == destination
        and page.locator(".entry,.folders a").count() == 0
        and page.locator('.crumb [aria-current="location"]').inner_text().strip()
        == name,
        "Test folder not empty or identifier changed",
    )
    page.get_by_text("Manage this folder", exact=True).click()
    page.get_by_text("Remove folder", exact=True).click()
    cleanup = page.locator('form:has(button[value="remove"])')
    require(
        cleanup.count() == 1
        and cleanup.locator('input[name="folder"]').input_value()
        == destination.split("=")[-1],
        "Unexpected test folder",
    )
    cleanup.locator("button").click()
    page.wait_for_url(ORIGIN + "/?folder=root")
    require(
        page.locator(".folders a").filter(has_text=name).count() == 0,
        "Test folder cleanup failed",
    )
    page.goto(query)
    page.locator('.crumb [data-location="all"][aria-current="location"]').wait_for()
    require(page.locator(".crumb [aria-current]").count() == 1, "Conflicting locations")
    check_pair()


def menu_check(p, path, title, own):
    # Use the newly created CSV only. No change to any existing file.
    p.goto(ORIGIN + "/?q=" + title.replace(" ", "%20"))
    row = p.locator(".entry").filter(has_text=title)
    for _ in range(5):
        if row.count() == 1:
            break
        p.wait_for_timeout(700)
        p.reload()
    require(
        row.count() == 1 and ORIGIN + row.locator(".row").get_attribute("href") == path,
        "Expected document missing from menu check",
    )
    row.locator('.file[data-rendered="text"] canvas').wait_for()
    if own:
        row.locator(".row").click(button="right")
    else:
        row.locator(".more").click()
    menu = p.locator("#file-menu")
    menu.wait_for(state="visible")
    require(
        menu.locator('[data-command="delete"]').is_visible() == own
        and menu.locator('[data-command="share"]').is_visible() == own
        and menu.locator('[data-command="pins"]').is_visible()
        and menu.locator('[data-command="stars"]').is_visible(),
        "Unexpected file commands for account",
    )
    require(
        menu.evaluate(
            """el=>{const r=el.getBoundingClientRect();return r.x>=0&&r.y>=0&&r.right<=innerWidth+1&&r.bottom<=innerHeight+1}"""
        ),
        "File menu outside window",
    )
    menu.locator('[data-command="properties"]').click()
    p.locator("#file-dialog").wait_for(state="visible")
    require(
        title in p.locator("#file-dialog .action-name").inner_text(),
        "Wrong document properties",
    )
    p.locator("#action-cancel").click()
    p.locator("#file-dialog").wait_for(state="hidden")
    p.goto(path)


def oversize_check(p, *, include_valid=False):
    # Construct the oversized selection in Edge only. Never POST it to AWS.
    control = p.locator("#file")
    start = p.url
    sent = []

    def track(req):
        if req.method == "POST" and req.url in (
            ORIGIN + "/upload",
            ORIGIN + "/batch-upload",
        ):
            sent.append(True)

    p.on("request", track)
    try:
        control.evaluate(
            """(field,keep)=>{
            const selection=new DataTransfer();
            selection.items.add(new File([new Uint8Array(10485761)],"over-limit.pdf",{type:"application/pdf"}));
            if(keep)selection.items.add(field.files[0]);
            field.files=selection.files;
            field.dispatchEvent(new Event("change",{bubbles:true}));
        }""",
            include_valid,
        )
        warning = p.locator("#file-issues")
        warning.wait_for(state="visible")
        require(
            "10 MiB" in warning.inner_text()
            and "over-limit.pdf" in warning.inner_text()
            and p.locator("form.upload button.primary").is_disabled(),
            "File limit not explained",
        )
        if include_valid:
            warning.get_by_role("button", name="Keep 1 valid file", exact=True).click()
            require(
                control.evaluate(
                    "f=>f.files.length===1 && f.files[0].name.endsWith('.csv')"
                )
                and p.locator("form.upload button.primary").is_enabled(),
                "Valid file was lost",
            )
        require(
            p.url == start and not sent,
            "Oversize selection left the page or started an upload",
        )
    finally:
        p.remove_listener("request", track)


def checks(a, s, password, report, save, *, live=False):
    watch_errors(a, report, "owner")
    watch_errors(s, report, "recipient")
    done = report["checks"] = []

    def passed(label):
        done.append(label)
        save()

    def open_page(p, url, status=200):
        response = p.goto(url)
        require(
            response and response.status == status and p.url == url,
            "Unexpected response for browser check",
        )

    def click(p, name):
        p.get_by_role("button", name=name, exact=True).click()

    def contents(p, expected):
        with p.expect_download() as info:
            p.locator(".heading .primary").click()
        require(info.value.path().read_bytes() == expected, "File bytes differ")

    def fit(p):
        require(
            p.evaluate("document.documentElement.scrollWidth <= innerWidth"),
            "Page overflow",
        )

    for p, user in ((a, "alex"), (s, "sam")):
        open_page(p, ORIGIN + "/login")
        fit(p)
        require("MyCloudVault" in p.title(), "Unexpected application")
        p.fill("#login", user)
        p.fill("#password", password[user])
        click(p, "Sign in")
        p.wait_for_url(ORIGIN + "/")
        require(
            p.locator("h1").inner_text() == "Documents",
            "Sign-in did not reach documents",
        )
        fit(p)
    passed("owner and recipient sign-in, desktop and narrow layouts")
    tag = "CloudCheck" + secrets.token_hex(6)

    def file(suffix):
        return {
            "name": tag + suffix + ".csv",
            "mimeType": "text/csv",
            "buffer": (tag + "," + suffix + "\n").encode(),
        }

    a.locator("button[popovertarget=new].primary").click()
    a.set_input_files("#file", file("A"))
    oversize_check(a, include_valid=True)
    a.locator("#new .primary").click()
    a.wait_for_url(re.compile(re.escape(ORIGIN) + r"/documents/[0-9a-f]{32}$"))
    path = a.url
    require(
        a.locator("h1").inner_text() == file("A")["name"], "Unexpected upload target"
    )
    report["test_file_state"] = "created"
    report["mixed_upload_verified"] = True
    passed("oversize blocked, valid selection kept and uploaded")
    # Only remove the exact second, random, freshly uploaded copy.
    open_page(a, ORIGIN + "/")
    a.locator("button[popovertarget=new].primary").click()
    duplicate = file("A")
    duplicate["buffer"] = file("B")["buffer"]
    a.set_input_files("#file", duplicate)
    a.locator("#new .primary").click()
    a.wait_for_url(re.compile(re.escape(ORIGIN) + r"/documents/[0-9a-f]{32}$"))
    second = a.url
    expected = tag + "A (1).csv"
    require(
        second != path and a.locator("h1").inner_text() == expected,
        "Duplicate was not numbered",
    )
    contents(a, duplicate["buffer"])
    verify_pair(a, tag, {path, second}, {file("A")["buffer"], duplicate["buffer"]})
    report["bulk_move_verified"] = True
    passed("two-file menu move, ZIP contents, drag back to Home and location state")
    open_page(a, second)
    require(
        a.url == second and a.locator("h1").inner_text() == expected,
        "Unexpected second document",
    )
    a.get_by_text("Remove document", exact=True).click()
    a.check("input[type=checkbox]")
    click(a, "Confirm removal")
    a.wait_for_url(ORIGIN + "/")
    open_page(a, second, 404)
    open_page(a, path)
    contents(a, file("A")["buffer"])
    report["duplicate_verified"] = True
    passed("same name, numbered copy, independent bytes and original preserved")
    open_page(s, path, 404)
    passed("access denied before sharing")
    a.fill("#recipient", "sam")
    click(a, "Share")
    # The recipient index can lag behind a successful share. Retry reads only.
    for _ in range(6):
        if a.get_by_role("button", name="Revoke").count():
            break
        a.wait_for_timeout(850)
        open_page(a, path)
    a.get_by_role("button", name="Revoke").wait_for()
    open_page(s, path)
    fit(s)
    require(s.locator("#title, #recipient").count() == 0, "Recipient controls")
    contents(s, file("A")["buffer"])
    passed("read-only access and exact download")
    menu_check(a, path, file("A")["name"], True)
    menu_check(s, path, file("A")["name"], False)
    report["actions_verified"] = True
    passed(
        "right click, narrow menu, owner and reader options, properties and CSV tile"
    )
    click(a, "Revoke")
    open_page(s, path + "/download/1", 404)
    passed("revocation")
    a.get_by_text("Upload new version").click()
    web_issue = a.locator("#file-issues")
    oversize_check(a)
    a.set_input_files("#file", file("B"))
    require(not web_issue.is_visible(), "Stale version warning")
    click(a, "Save new version")
    a.get_by_text("Restore version 1").wait_for()
    contents(a, file("B")["buffer"])
    report["version_warning_verified"] = True
    passed("version warning cleared, second version and exact download")
    click(a, "Restore version 1")
    a.get_by_text("Restore version 2").wait_for()
    contents(a, file("A")["buffer"])
    passed("restored bytes")
    title = tag + " revised"
    a.fill("#title", title)
    click(a, "Save title")
    a.get_by_role("heading", name=title, exact=True).wait_for()
    open_page(a, ORIGIN + "/")
    a.fill("input[type=search]", title)
    click(a, "Search")
    for attempt in range(6):
        if a.locator(".row").count():
            break
        a.wait_for_timeout(900)
        a.reload()
    a.locator("[data-sort=size]").click()
    require("sort=size" in a.url, "Size sorting unavailable")
    a.locator("[data-sort=updated]").click()
    require("sort=updated" in a.url, "Date sorting unavailable")
    a.locator("select[name=kind]").select_option("csv")
    click(a, "Apply")
    require(
        "kind=csv" in a.url and a.locator(".row").count() == 1,
        "File type filter failed",
    )
    a.locator("input[name=item]").check()
    with a.expect_download() as event:
        click(a, "Download selected")
    import zipfile

    with zipfile.ZipFile(event.value.path()) as archive:
        require(
            len(archive.namelist()) == 1
            and archive.read(archive.namelist()[0]) == file("A")["buffer"],
            "Selected file differs",
        )
    with a.expect_download() as event:
        a.locator(".quick").click()
    require(
        event.value.path().read_bytes() == file("A")["buffer"],
        "Quick download mismatch",
    )
    report["explorer_verified"] = True
    passed("CSV upload, size and date controls, filter, single and ZIP downloads")
    rows = a.locator(".row")
    require(
        rows.count() == 1 and ORIGIN + rows.first.get_attribute("href") == path,
        "Search result mismatch",
    )
    rows.first.click()
    require(
        a.url == path and a.locator("h1").inner_text() == title,
        "Wrong document, stopped before removal",
    )
    passed("rename and search")
    a.locator("pre[data-excerpt]").filter(has_text=tag + ",A").wait_for()
    require("MYT" in a.locator(".events").inner_text(), "Missing local time label")
    passed("restored CSV preview and MYT activity")
    doc = path.rsplit("/", 1)[-1]
    # Re-grant access solely to the run-specific document to test private recovery.
    a.fill("#recipient", "sam")
    click(a, "Share")
    open_page(s, path)
    s.locator("pre[data-excerpt]").filter(has_text=tag + ",A").wait_for()
    require(
        a.url == path and a.locator("h1").inner_text() == title,
        "Wrong recovery subject",
    )
    a.get_by_text("Remove document", exact=True).click()
    a.check("input[type=checkbox]")
    click(a, "Confirm removal")
    a.wait_for_url(ORIGIN + "/")
    open_page(a, path, 404)
    open_page(s, path, 404)
    opened = time.monotonic()
    form = a.locator(f'form[action="/bin/{doc}/recover"]')
    for attempt in range(6):
        open_page(a, ORIGIN + "/bin")
        if form.count() == 1:
            break
        a.wait_for_timeout(900)
    require(
        form.count() == 1 and title in form.locator("xpath=..").inner_text(),
        "Test document unavailable in bin",
    )
    form.get_by_role("button", name="Recover file", exact=True).click()
    a.wait_for_url(path)
    require(
        a.url == path and a.locator("h1").inner_text() == title,
        "Recovery target mismatch",
    )
    contents(a, file("A")["buffer"])
    open_page(s, path, 404)
    open_page(s, ORIGIN + f"/files/{doc}/1/preview", 404)
    report["bin_check_seconds"] = round(time.monotonic() - opened, 3)
    report["recovery_verified"] = True
    passed("private bin recovery, matching bytes and denied former recipient preview")
    require(
        a.url == path and a.locator("h1").inner_text() == title,
        "Unexpected file before final removal",
    )
    a.get_by_text("Remove document", exact=True).click()
    a.check("input[type=checkbox]")
    click(a, "Confirm removal")
    a.wait_for_url(ORIGIN + "/")
    open_page(a, path, 404)
    report["test_file_state"] = "hidden, recovery data retained"
    passed("test document removed from view")
    # Upload a tiny known clip, verify the frame, then recycle only that test document.
    import samples

    clip = tag + "Motion.mp4"
    open_page(a, ORIGIN + "/?q=" + tag)
    a.locator("button[popovertarget=new].primary").click()
    a.set_input_files(
        "#file", dict(name=clip, mimeType="video/mp4", buffer=samples.CLIP)
    )
    a.locator("#new .primary").click()
    a.wait_for_url(re.compile(re.escape(ORIGIN) + r"/documents/[0-9a-f]{32}$"))
    clip_url = a.url
    require(
        clip_url not in (path, second) and a.locator("h1").inner_text() == clip,
        "Unexpected clip upload",
    )
    contents(a, samples.CLIP)
    open_page(a, ORIGIN + "/?q=" + tag + "Motion")
    item = a.locator(".entry").filter(has_text=clip)
    for _ in range(6):
        if item.count():
            break
        a.wait_for_timeout(750)
        a.reload()
    require(
        item.count() == 1
        and ORIGIN + item.locator(".row").get_attribute("href") == clip_url,
        "Wrong video row",
    )
    frame = item.locator('[data-rendered="video"] canvas')
    frame.wait_for(state="visible", timeout=20000)
    require(
        frame.evaluate("""c=>{
        const ctx=c.getContext('2d');
        const centre=ctx.getImageData(72,72,1,1).data, edge=ctx.getImageData(8,8,1,1).data;
        return centre[0]>205 && centre[1]>205 && edge[2]>edge[0]+40;
    }"""),
        "Video thumbnail pixels differ",
    )
    item.locator(".row").click(button="right")
    a.locator('#file-menu [data-command="delete"]').click()
    dialog = a.locator("#file-dialog")
    require(
        dialog.locator(".action-name").inner_text() == clip
        and ORIGIN + dialog.locator("form").get_attribute("action")
        == clip_url + "/delete",
        "Unexpected menu target",
    )
    dialog.locator('[name="confirm"]').check()
    a.locator("#action-submit").click()
    a.wait_for_url(ORIGIN + "/")
    open_page(a, clip_url, 404)
    report["mp4_frame_verified"] = True
    passed("MP4 pixels, exact video bytes and scoped menu removal")
    for p in (s, a):
        open_page(p, ORIGIN + "/")
        click(p, "Sign out")
        p.wait_for_url(ORIGIN + "/login")
        open_page(p, path, 401)
    passed("both users signed out and access denied")
    if not (live and single_read_failure(report)):
        verify_browser(report)


def sign_in(j, login, password):
    r = j.goto(ORIGIN + "/login")
    require(r and r.status == 200 and j.url == ORIGIN + "/login", "Sign-in unavailable")
    j.fill("#login", login)
    j.fill("#password", password)
    j.get_by_role("button", name="Sign in", exact=True).click()
    j.wait_for_url(ORIGIN + "/")
    require(
        j.locator("h1").inner_text() == "Documents"
        and j.locator(".user").get_by_text("@" + login, exact=True).count() == 1,
        "Wrong workspace after sign-in",
    )


def register(j, info, report, save):
    report["registration"] = "STARTED"
    save()
    response = j.goto(ORIGIN + "/login")
    require(response and response.status == 200, "Sign-in page unavailable")
    j.get_by_role("link", name="Create account", exact=True).click()
    j.wait_for_url(ORIGIN + "/join")
    require(
        j.locator("#invitation").count() == 0
        and j.locator("input:not([type=hidden])").count() == 4,
        "Unexpected registration fields",
    )
    if j.viewport_size is not None:
        j.set_viewport_size({"width": 390, "height": 850})
        require(
            j.evaluate("document.documentElement.scrollWidth <= innerWidth"),
            "Registration overflow",
        )
        j.set_viewport_size({"width": 1366, "height": 850})
    for key, value in [
        ("name", "Workspace Check"),
        ("login", info["login"]),
        ("password", info["password"]),
        ("repeat", info["password"]),
    ]:
        j.fill("#" + key, value)
    with j.expect_response(
        lambda r: r.url == ORIGIN + "/join" and r.request.method == "POST"
    ) as event:
        j.get_by_role("button", name="Create account", exact=True).click()
    report["registration_http"] = event.value.status
    require(event.value.status == 303, "Account creation did not succeed")
    j.wait_for_url(ORIGIN + "/login")
    report["registration"] = "CREATED"
    save()
    sign_in(j, info["login"], info["password"])
    report["registration"] = "REGISTERED_AND_SIGNED_IN"
    report["checks"].append("registration, sign-in and correct new dashboard")
    save()


def prepare(b, password, qa, report, say, save):
    # A failed registration must never be counted as passing the website checks.
    j = page(b, None)
    watch_errors(j, report, "new")
    try:
        register(j, qa(), report, save)
        return j
    except Exception as exc:
        report["registration_failure"] = (
            str(exc) if isinstance(exc, Stop) else type(exc).__name__
        )
        save()
        say(
            "Registration check incomplete. Trying the existing AWS account for interactive use."
        )
        alt = page(b, None)
        watch_errors(alt, report, "fallback")
        sign_in(alt, "alex", password["alex"])
        j.context.close()
        return alt


def completed(state):
    end = state.get("end_reason")
    return bool(
        state.get("requested_seconds") == 900
        and state.get("ready")
        and state.get("announced")
        and state.get("ended_utc")
        and state.get("elapsed_seconds", -1) >= 0
        and (
            end == "window_closed"
            or (end == "timer_completed" and state["elapsed_seconds"] >= 900)
        )
    )


def interact(b, j, report, say, save, start, *, rehearsal=False):
    # The timer starts after an authenticated dashboard has been verified.
    require(
        time.time() - start < 27 * 60,
        "Insufficient time left for a full interactive window",
    )
    j.bring_to_front()
    state = report["interactive"] = {
        "ready": False,
        "announced": False,
        "requested_seconds": 2 if rehearsal else 900,
        "account": "new QA account"
        if report.get("registration") == "REGISTERED_AND_SIGNED_IN"
        else "existing QA account",
        "manual_registration_http": [],
    }

    def response(r):
        if (
            r.url == ORIGIN + "/join"
            and r.request.method == "POST"
            and len(state["manual_registration_http"]) < 20
        ):
            state["manual_registration_http"].append(r.status)

    j.context.on("response", response)
    save()
    require(b.is_connected() and j.context.pages, "Browser closed before handover")
    if rehearsal:
        say("Local Edge handover rehearsal. No action needed.")
    else:
        say("Edge is yours. You are signed in. The 15-minute timer starts now.")
        say(
            "Use Sign out, then Create account for a personal workspace. No code is needed."
        )
        say(
            "Close all the managed Edge tabs to finish early. Keep this PC awake and Git Bash open."
        )
    state.update(ready=True, announced=True, started_utc=now())
    begun = time.monotonic()
    save()
    notices = [] if rehearsal else [600, 300, 60]
    while True:
        seconds = state["requested_seconds"] - (time.monotonic() - begun)
        if seconds <= 0:
            state["end_reason"] = "timer_completed"
            break
        if not b.is_connected() or not j.context.pages:
            state["end_reason"] = "window_closed"
            break
        if notices and seconds <= notices[0]:
            say(str(notices.pop(0) // 60) + " minute(s) remaining.")
        try:
            j.context.pages[0].wait_for_timeout(min(1000, max(1, int(seconds * 1000))))
        except Exception:
            if b.is_connected() and j.context.pages:
                raise
            state["end_reason"] = "window_closed"
            break
    state["elapsed_seconds"] = round(time.monotonic() - begun, 1)
    state["ended_utc"] = now()
    save()
    say(
        "Interactive window ended: "
        + state["end_reason"]
        + " after "
        + str(state["elapsed_seconds"])
        + " seconds."
    )
    if state["manual_registration_http"]:
        say(
            "Manual registration response(s): " + str(state["manual_registration_http"])
        )


def run(dns, password, report, qa, say, save, start):
    from playwright.sync_api import sync_playwright

    ip = destination(dns)
    with sync_playwright() as p:
        b = p.chromium.launch(
            channel="msedge",
            headless=False,
            timeout=20000,
            args=[
                "--start-maximized",
                "--no-proxy-server",
                "--host-resolver-rules=MAP " + HOST + " " + ip,
                "--disable-background-networking",
            ],
        )
        try:
            a = page(b)
            s = page(b, 390)
            checks(a, s, password, report, save, live=True)
            j = prepare(b, password, qa, report, say, save)
            a.context.close()
            s.context.close()
            j.bring_to_front()
            handover_check(j, report, say, save)
            report["interactive_layout"] = layout(j, native=True)
            save()
            interact(b, j, report, say, save, start)
            verify_browser(report)
        finally:
            if b.is_connected():
                b.close()
