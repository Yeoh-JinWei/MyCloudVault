"""No AWS. The packaged workflows use an isolated, temporary local workspace."""

import json
import logging
import re
import secrets
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

import device
import web
from werkzeug.serving import make_server

import records

REPORT = Path(__file__).resolve().parent.parent / "private" / "handover-edge-check.json"


def save_result(report, path=REPORT):
    path.parent.mkdir(parents=True, exist_ok=True)
    records.write(path, report)


def note(report, stage):
    report["stage"] = stage
    print("Local Edge | " + stage, flush=True)


def summarise(exc, credentials):
    # Report only the first line, never a call log, DOM, headers or traceback text.
    message = str(exc).splitlines()
    message = message[0] if message else "No additional message"
    for secret in credentials:
        if secret:
            message = message.replace(secret, "[redacted]")
    message = re.sub(
        r"(?i)(?:https?://|[a-z]:[\\/])[^\n]*", "[location removed]", message
    )
    message = re.sub(
        r"(?i)(password|secret|csrf|cookie|authorization|token)\b.*",
        "[private detail removed]",
        message,
    )
    message = re.sub(r"[a-zA-Z0-9_-]{24,}", "[value removed]", message)
    frames = traceback.extract_tb(exc.__traceback__)
    return {
        "type": type(exc).__name__,
        "message": message[:240],
        "locations": [
            [Path(f.filename).name, f.lineno]
            for f in frames
            if Path(f.filename).name in ("web.py", "edge_check.py")
        ],
    }


def image_ready(image, expected, src, expect):
    image.wait_for(state="visible", timeout=15000)
    web.require(image.get_attribute("src") == src, "Incorrect image location")
    # Locator assertions retry on the current document without page.wait_for_function.
    for prop, value in [
        ("complete", True),
        ("naturalWidth", expected[0]),
        ("naturalHeight", expected[1]),
    ]:
        expect(image).to_have_js_property(prop, value, timeout=15000)


def check_png(response, report, label):
    report.setdefault("images", {})[label] = {
        "http": response.status,
        "mime": response.headers.get("content-type", "").split(";")[0][:45],
    }
    web.require(
        response.status == 200 and report["images"][label]["mime"] == "image/png",
        label + " did not return a PNG with HTTP 200",
    )


def rehearsal(p, report):
    """Use only the empty account created inside the temporary local database."""
    import io

    from PIL import Image
    from playwright.sync_api import expect

    note(report, "Create folders")

    def press(name):
        p.get_by_role("button", name=name, exact=True).click()

    for name in ("Cloud", "Evidence"):
        press("New folder")
        p.fill("#folder-name", name)
        press("Create folder")
        p.locator(".crumb").get_by_text(name, exact=True).wait_for()
    note(report, "Upload PNG and TXT together")
    buf = io.BytesIO()
    Image.new("RGB", (240, 160), "#5742b7").save(buf, "PNG")
    p.locator("button[popovertarget=new].primary").click()
    p.set_input_files(
        "#file",
        [
            {
                "name": "workspace-photo.png",
                "mimeType": "image/png",
                "buffer": buf.getvalue(),
            },
            {
                "name": "workspace-notes.txt",
                "mimeType": "text/plain",
                "buffer": b"Cloud file check",
            },
        ],
    )
    photo = p.locator(".row").filter(has_text="workspace-photo.png")
    with p.expect_response(
        lambda res: (
            res.url.startswith(web.ORIGIN + "/files/")
            and res.url.endswith("/1/thumbnail")
        ),
        timeout=15000,
    ) as thumb:
        p.locator("#new .primary").click()
        photo.wait_for(state="visible")
        web.require(p.locator(".row").count() == 2, "Batch upload check failed")
        photo.scroll_into_view_if_needed()
    note(report, "Check thumbnail response")
    path = photo.get_attribute("href") or ""
    web.require(
        re.fullmatch(r"/documents/[0-9a-f]{32}", path), "Unexpected image document path"
    )
    asset = "/files/" + path.split("/")[-1] + "/1/"
    web.require(
        thumb.value.url == web.ORIGIN + asset + "thumbnail",
        "Unexpected thumbnail response",
    )
    check_png(thumb.value, report, "thumbnail")
    note(report, "Check thumbnail pixels")
    image_ready(photo.locator("img.thumb"), (132, 88), asset + "thumbnail", expect)
    report["images"]["thumbnail"]["decoded"] = [132, 88]
    note(report, "Open the uploaded photo")
    with p.expect_response(web.ORIGIN + asset + "preview", timeout=15000) as preview:
        photo.click()
        p.wait_for_url(web.ORIGIN + path, wait_until="domcontentloaded", timeout=15000)
        expect(p.locator("h1")).to_have_text("workspace-photo.png", timeout=15000)
        note(report, "Check full preview response")
    check_png(preview.value, report, "preview")
    note(report, "Check full preview pixels")
    image_ready(p.locator("section.preview img"), (240, 160), asset + "preview", expect)
    report["images"]["preview"]["decoded"] = [240, 160]
    note(report, "Favourite and pin the photo")
    p.locator('button[value="stars"]').click()
    p.locator('button[value="stars"]').filter(has_text="Favourited").wait_for()
    press("Pin to top")
    p.get_by_role("button", name="Unpin", exact=True).wait_for()
    note(report, "Check phone, laptop and maximised desktop layouts")
    p.goto(web.ORIGIN + "/")
    report["layouts"] = []
    for width, height in [(390, 844), (1366, 768), (1920, 940)]:
        p.set_viewport_size({"width": width, "height": height})
        metrics = web.layout(p)
        web.require(metrics["width"] == width, "Unexpected emulated width")
        report["layouts"].append(metrics)
    p.set_viewport_size({"width": 1366, "height": 850})
    note(
        report,
        "Catch empty, unsupported, JSON and excessive selections without leaving Documents",
    )
    p.locator("button[popovertarget=new].primary").click()
    bad = p.locator("#file-issues")
    for name, size, count, expected in [
        ("zero.txt", 0, 1, "empty"),
        ("tool.exe", 8, 1, "Unsupported"),
        ("large.json", 2097153, 1, "2 MiB"),
        ("notes.txt", 1, 9, "up to 8"),
    ]:
        p.locator("#file").evaluate(
            """(field,info)=>{
          const dt=new DataTransfer(),[name,size,count]=info;
          for(let i=0;i<count;i++)dt.items.add(new File([new Uint8Array(size)],i+name));
          field.files=dt.files;field.dispatchEvent(new Event("change",{bubbles:true}));
        }""",
            [name, size, count],
        )
        web.require(
            expected in bad.inner_text() and p.locator("#new .primary").is_disabled(),
            "Preflight feedback missing",
        )
    report["upload_selection_errors_verified"] = True
    note(report, "Reject an invalid image without leaving the upload form")
    p.set_input_files(
        "#file",
        {"name": "invalid.png", "mimeType": "image/png", "buffer": b"ordinary text"},
    )
    with p.expect_response(
        lambda r: r.url == web.ORIGIN + "/upload" and r.request.method == "POST"
    ) as response:
        p.locator("#new .primary").click()
    web.require(response.value.status == 400, "Invalid PNG was not rejected")
    bad.wait_for(state="visible")
    web.require(
        "PNG" in bad.inner_text()
        and p.url == web.ORIGIN + "/"
        and p.locator("#new").is_visible(),
        "Invalid file lost the workspace",
    )
    p.set_input_files(
        "#file", {"name": "fixed.txt", "mimeType": "text/plain", "buffer": b"ok"}
    )
    web.require(
        not bad.is_visible() and p.locator("#new .primary").is_enabled(),
        "Picker could not recover",
    )
    report["inline_content_error_verified"] = True
    p.goto(web.ORIGIN + "/?q=invalid.png")
    web.require(
        p.locator("h1").inner_text() == "Documents" and p.locator(".row").count() == 0,
        "Invalid upload listed",
    )
    report["invalid_image_rejected"] = True
    p.goto(web.ORIGIN + "/?scope=starred")
    web.require(
        p.locator(".row").count() == 1
        and "workspace-photo.png" in p.locator(".row").inner_text(),
        "Favourite mismatch",
    )
    print(
        "Local folders, batch upload, image preview, favourites and pinning passed.",
        flush=True,
    )


def menu_action(p, report, row, command, intent="single"):
    """Only open once, validate the target and click the selected command once."""
    label = f"File menu · {command} · {intent}"
    note(report, label + " · open")
    trigger = row.locator(".more")
    menu = p.locator("#file-menu")
    button = menu.locator(f'[data-command="{command}"]')
    try:
        p.wait_for_load_state("load")
        trigger.scroll_into_view_if_needed()
        trigger.click()
        note(report, label + " · visible")
        menu.wait_for(state="visible", timeout=4500)
        web.require(
            trigger.get_attribute("aria-expanded") == "true", "Incorrect menu source"
        )
        button.wait_for(state="visible", timeout=4500)
        if command in ("stars", "pins"):
            web.require(
                button.get_attribute("data-intent") == intent,
                "Unexpected favourite or pin state",
            )
        note(report, label + " · click")
        button.click()
        note(report, label + " · verify")
    except Exception:
        # Record only state flags, never page content, URLs or form values.
        report["menu_probe"] = {"command": command, "intent": intent}
        try:
            report["menu_probe"].update(
                visible=menu.is_visible(),
                command_visible=button.is_visible(),
                expanded=trigger.get_attribute("aria-expanded", timeout=700) == "true",
                notice_visible=p.locator("#action-message").is_visible(),
            )
        except Exception:
            report["menu_probe"]["state_unavailable"] = True
        raise


def gallery(p, report):
    """Local only. All inputs are generated non-personal test files."""
    import samples

    note(report, "Check MP4, PDF and WAV thumbnails")
    p.goto(web.ORIGIN + "/")
    p.locator("button[popovertarget=new].primary").click()
    p.set_input_files(
        "#file",
        [
            dict(name="tile-motion.mp4", mimeType="video/mp4", buffer=samples.CLIP),
            dict(
                name="tile-sheet.pdf", mimeType="application/pdf", buffer=samples.PAGE
            ),
            dict(name="tile-sound.wav", mimeType="audio/wav", buffer=samples.audio()),
        ],
    )
    p.locator("#new .primary").click()
    report["tiles"] = {}
    for kind in ("video", "pdf", "audio", "text"):
        tile = p.locator(f'.entry[data-kind="{kind}"] .file').first
        tile.wait_for(state="visible")
        tile.scroll_into_view_if_needed()
        note(report, "Check " + kind + " tile")
        canvas = p.locator(f'.file[data-rendered="{kind}"] canvas').first
        canvas.wait_for(state="visible", timeout=20000)
        painted = canvas.evaluate("""c=>{
            const ctx=c.getContext('2d'), data=ctx.getImageData(0,0,c.width,c.height).data;
            const colours=new Set();
            for(let i=0;i<data.length;i+=4)
              if(data[i+3]>200) colours.add((data[i]>>5)*64+(data[i+1]>>5)*8+(data[i+2]>>5));
            return colours.size>=2 && c.width===144 && c.height===144;
        }""")
        web.require(painted, "Missing thumbnail pixels")
        report["tiles"][kind] = painted
    note(report, "File menu, keyboard, favourite, move and confirmed removal")
    row = p.locator('.entry[data-filename="tile-motion.mp4"]')
    menu = p.locator("#file-menu")
    dialog = p.locator("#file-dialog")

    def action(command, intent="single"):
        menu_action(p, report, row, command, intent)

    row.locator(".row").press("Shift+F10")
    menu.wait_for(state="visible")
    p.keyboard.press("Escape")
    menu.wait_for(state="hidden")
    for action_id, attr in [("stars", "star"), ("pins", "pin")]:
        for expected in ("1", "0"):
            action(action_id, "add" if expected == "1" else "remove")
            p.locator(
                f'.entry[data-filename="tile-motion.mp4"][data-{attr}="{expected}"]'
            ).wait_for()
    action("move")
    p.locator("#destination").select_option(label="Cloud / Evidence")
    p.locator("#action-submit").click()
    p.locator(".crumb").get_by_text("Evidence", exact=True).wait_for()
    row.wait_for()
    action("rename")
    p.fill("#action-title", "Motion review")
    p.locator("#action-submit").click()
    p.get_by_role("heading", name="Motion review", exact=True).wait_for()
    p.goto(web.ORIGIN + "/?q=Motion")
    action("delete")
    p.locator("#action-cancel").click()
    dialog.wait_for(state="hidden")
    row.wait_for()
    action("delete")
    dialog.locator("[name=confirm]").check()
    p.locator("#action-submit").click()
    p.wait_for_url(web.ORIGIN + "/")
    web.require(row.count() == 0, "Removed video remains active")
    p.goto(web.ORIGIN + "/bin")
    p.get_by_text("Motion review", exact=True).first.wait_for()
    report["local_menu_actions_verified"] = True
    note(report, "Check storage totals and the PDF preview response")
    p.goto(web.ORIGIN + "/")
    owned = p.locator(".entry input[name=item]").all()
    total = sum(int(x.get_attribute("data-bytes")) for x in owned)
    label = (
        f"{total / 1048576:.1f} MiB"
        if total >= 1048576
        else f"{total / 1024:.1f} KiB"
        if total >= 1024
        else f"{total} B"
    )
    web.require(
        len(owned) == 4 and p.locator(".space strong").inner_text().strip() == label,
        "Active storage total differs",
    )
    report["local_storage_verified"] = True
    p.locator('.entry[data-filename="tile-sheet.pdf"] .row').click()
    frame = p.locator('iframe[title="PDF preview"]')
    frame.wait_for(state="attached")
    src = frame.get_attribute("src") or ""
    web.require(
        re.fullmatch(r"/files/[a-f0-9]{32}/1/preview", src), "PDF link mismatch"
    )
    preview = p.request.get(web.ORIGIN + src, max_redirects=0)
    web.require(
        preview.status == 200
        and preview.headers.get("content-type", "").split(";")[0] == "application/pdf"
        and preview.body() == samples.PAGE,
        "Unexpected PDF response",
    )
    report["pdf_response_verified"] = True


def check_organiser(p, report):
    """Use the local temporary account to check file drops, progress and page controls."""
    note(report, "Drop two PC files into a folder and check the upload state")
    p.goto(web.ORIGIN + "/")
    folder = p.locator('.folders a[data-label="Cloud"]')
    folder.evaluate("""target=>{
        const bag=new DataTransfer();
        for(const name of ['First-drop.txt','Next-drop.txt']){
          bag.items.add(new File(['Local folder check'],name,{type:'text/plain'}));
        }
        target.dispatchEvent(new DragEvent('drop',{dataTransfer:bag,bubbles:true,cancelable:true}));
    }""")
    panel = p.locator("#new")
    panel.wait_for(state="visible")
    web.require(
        "Cloud" in panel.locator(".upload-target").inner_text(),
        "Drop target was not kept",
    )
    panel.locator("form").evaluate("""f=>f.addEventListener('submit',()=>{
      const visible=!f.querySelector('.upload-meter').hidden && f.getAttribute('aria-busy')==='true';
      sessionStorage.setItem('upload-busy-check',String(visible));
    },{once:true})""")
    panel.locator("button.primary").click()
    p.locator('.crumb [aria-current="location"]').filter(has_text="Cloud").wait_for()
    web.require(
        p.evaluate("sessionStorage.getItem('upload-busy-check')") == "true",
        "Upload loading state missing",
    )
    expected = {"First-drop.txt", "Next-drop.txt"}

    def names():
        return set(p.locator(".entry .row strong").all_inner_texts())

    web.require(names() == expected, "Drop did not save the two files")
    note(report, "Check grouped favourites and pins without changing other files")
    for action, attr in (("stars", "star"), ("pins", "pin")):
        for target_value in ("1", "0"):
            p.locator("#all-files").check()
            menu_action(
                p,
                report,
                p.locator(".entry").first,
                action,
                "add" if target_value == "1" else "remove",
            )
            p.locator(f'.entry[data-{attr}="{target_value}"]').nth(1).wait_for()
            web.require(names() == expected, "Batch mark changed visible files")
    report["group_marks_verified"] = True
    p.locator('[data-view="grid"]').click()
    p.locator(".list.grid").wait_for()
    for width in (390, 1366):
        p.set_viewport_size({"width": width, "height": 850})
        web.layout(p)
    p.locator("#all-files").check()
    p.locator(".pick select").select_option(label="Cloud / Evidence")
    p.locator(".pick button[value=move]").click()
    p.locator('.crumb [aria-current="location"]').filter(has_text="Evidence").wait_for()
    web.require(expected <= names(), "Move selected lost a document")
    p.locator('.crumb [data-location="all"]').click()
    p.locator('.crumb [data-location="all"][aria-current="location"]').wait_for()
    web.require(
        p.locator(".crumb [aria-current]").count() == 1, "Multiple active locations"
    )
    # Drag two checked rows onto a folder tile, leaving the other files untouched.
    for name in sorted(expected):
        p.locator('.entry[data-filename="' + name + '"] [name=item]').check()
    p.locator('.entry[data-filename="First-drop.txt"] .row').drag_to(
        p.locator('.folders a[data-label="Cloud"]')
    )
    p.locator('.crumb [aria-current="location"]').filter(has_text="Cloud").wait_for()
    web.require(names() == expected, "Folder tile drop did not move the selected pair")
    report["pc_drop_and_loading"] = True
    report["grid_and_folder_drop"] = True


def run(report, passwords):
    from playwright.sync_api import sync_playwright

    logging.getLogger("werkzeug").disabled = True
    with tempfile.TemporaryDirectory() as temp:
        app = device.make(Path(temp) / "checks.db")
        server = make_server("127.0.0.1", 0, app)
        web.ORIGIN = "http://127.0.0.1:" + str(server.server_port)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as tools:
                b = tools.chromium.launch(
                    channel="msedge", headless=True, timeout=20000
                )
                try:
                    for u in ("alex", "sam"):
                        note(report, "Local registration " + str(len(passwords) + 1))
                        p = web.page(b)
                        web.watch_errors(p, report)
                        passwords[u] = secrets.token_urlsafe(18)
                        web.register(
                            p,
                            dict(login=u, password=passwords[u]),
                            report,
                            lambda: None,
                        )
                        if u == "alex":
                            rehearsal(p, report)
                            gallery(p, report)
                            check_organiser(p, report)
                        p.context.close()
                    note(report, "Verify handover without fixed viewport")
                    native = web.page(b, None)
                    web.watch_errors(native, report)
                    try:
                        web.sign_in(native, "alex", passwords["alex"])
                        web.handover_check(native, report, print, lambda: None)
                        report["native_layout"] = web.layout(native, native=True)
                        note(
                            report, "Check local interactive handover and report writes"
                        )
                        trial = {"registration": report.get("registration")}
                        log = Path(temp) / "session.json"
                        web.interact(
                            b,
                            native,
                            trial,
                            print,
                            lambda: records.checkpoint(log, trial),
                            time.time(),
                            rehearsal=True,
                        )
                        saved = json.loads(log.read_text(encoding="utf8"))[
                            "interactive"
                        ]
                        web.require(
                            saved.get("announced")
                            and saved.get("end_reason") == "timer_completed"
                            and saved.get("elapsed_seconds", 0) >= 2,
                            "Local handover rehearsal failed",
                        )
                        report["local_handover_rehearsal"] = True
                    finally:
                        native.context.close()
                    note(report, "Two-account document checks")
                    web.checks(
                        web.page(b),
                        web.page(b, 390),
                        passwords,
                        report,
                        lambda: (
                            note(report, "Passed " + report["checks"][-1])
                            if report["checks"]
                            else None
                        ),
                    )
                finally:
                    b.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
            app.extensions["source_directory"].cleanup()


def main():
    report = {
        "started_utc": web.now(),
        "scope": "temporary local database",
        "stage": "Launch local Edge",
        "checks": [],
        "status": "STARTED",
    }
    passwords = {}
    save_result(report)
    try:
        run(report, passwords)
        report.update(status="EDGE_LOCAL_PASSED", stage="Local checks complete")
    except Exception as exc:
        error = summarise(exc, passwords.values())
        report.update(status="EDGE_LOCAL_FAILED", error=error)
        print("Local browser check stopped before AWS deployment.", flush=True)
        print(
            report["stage"],
            error["type"],
            error["message"],
            error["locations"],
            flush=True,
        )
    finally:
        report["finished_utc"] = web.now()
        save_result(report)
        print(
            "Local report saved in phase3/private/handover-edge-check.json",
            flush=True,
        )
    print(report["status"], flush=True)
    return 0 if report["status"] == "EDGE_LOCAL_PASSED" else 1


if __name__ == "__main__":
    sys.exit(main())
