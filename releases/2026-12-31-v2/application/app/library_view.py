"""Private user organisation, access-checked previews and reversible removal."""

import hashlib
import io
import json
import re
import secrets
import unicodedata
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from xml.parsers import expat

from flask import (
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from PIL import Image, ImageOps

from .formats import CATEGORIES, MEDIA, OFFICE, OPEN, TEXT
from .store import Problem, read_bytes

MYT = timezone(timedelta(hours=8), "MYT")


def myt(stamp, fmt="%d %b %Y · %H:%M"):
    t = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("Expected UTC date")
    return t.astimezone(MYT).strftime(fmt)


def prefs(v, uid):
    rev, state = v.preferences(uid)
    for field in ("folders", "place", "stars", "pins"):
        state.setdefault(field, {})
    return rev, state


def path_of(folders, node):
    parts = []
    while node:
        if node not in folders or len(parts) >= 6:
            raise Problem("Folder is unavailable. Refresh your workspace.", 409)
        row = folders[node]
        parts.insert(0, (node, row["name"]))
        node = row["parent"]
    return parts


def directory(folders):
    return sorted(
        [(k, " / ".join(n for _, n in path_of(folders, k))) for k in folders],
        key=lambda x: x[1].casefold(),
    )


def save(v, uid, rev, state):
    payload = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
    if len(payload.encode()) > 180000:
        raise Problem("The folder and favourite list is full.")
    v.save_preferences(uid, rev, payload)


def selection(v, uid):
    # A detail form names a single document. List and menu forms repeat item.
    docs = request.form.getlist("doc")
    items = request.form.getlist("item")
    if docs and items or len(docs) > 1 or len(request.form.getlist("folder")) > 1:
        raise Problem("Ambiguous selection. Refresh your files and try again.")
    if not 1 <= len(docs or items) <= 16:
        raise Problem("Select one to 16 files on this page.")
    ids = []
    for value in docs or items:
        match = re.fullmatch(r"([0-9a-f]{32})(?:-([1-9][0-9]{0,8}))?", value)
        if not match or bool(items) != bool(match[2]) or match[1] in ids:
            raise Problem("Select distinct, current files.")
        doc, version = match.groups()
        record = v.meta(uid, doc)
        if version and int(version) != int(record["current_version"]):
            raise Problem("A file has changed. Refresh the list and try again.", 409)
        ids.append(doc)
    return ids


def organise(v):
    uid = g.user["user_id"]
    cmd = request.form.get("action")
    rev, state = prefs(v, uid)
    folders = state["folders"]
    node = request.form.get("folder", "")
    path = path_of(folders, node)
    if cmd in ("new", "rename", "remove"):
        if cmd != "new" and not node:
            abort(400)
        parent = node if cmd == "new" else folders[node]["parent"]
        if cmd == "remove":
            if any(x["parent"] == node for x in folders.values()):
                raise Problem("Move or remove the subfolders first.", 409)
            # Only virtual folders are removed. Existing files return to their parent.
            for doc, loc in list(state["place"].items()):
                if loc == node:
                    if parent:
                        state["place"][doc] = parent
                    else:
                        state["place"].pop(doc)
            folders.pop(node)
            node = parent
            flash("Folder removed. Its files are in the parent folder.")
        else:
            name = unicodedata.normalize("NFC", request.form.get("name", "").strip())
            if (
                not (1 <= len(name) <= 48 and name.isprintable())
                or name in (".", "..")
                or any(c in name for c in "/\\")
            ):
                raise Problem(
                    "Enter a folder name of up to 48 characters without slashes."
                )
            if any(
                f["parent"] == parent
                and f["name"].casefold() == name.casefold()
                and (cmd == "new" or k != node)
                for k, f in folders.items()
            ):
                raise Problem("A folder with this name already exists here.", 409)
            if cmd == "new":
                if len(path) >= 6 or len(folders) >= 200:
                    raise Problem("Use at most six levels and 200 folders.")
                node = secrets.token_hex(12)
            folders[node] = {"parent": parent, "name": name}
            flash("Folder saved.")
        save(v, uid, rev, state)
        return redirect(url_for("dashboard", folder=node or "root"), 303)
    if cmd in ("stars", "pins", "move"):
        ids = selection(v, uid)
        if cmd == "move":
            for doc in ids:
                if node:
                    state["place"][doc] = node
                else:
                    state["place"].pop(doc, None)
            # One revision-checked preferences write, after every authorisation check.
            save(v, uid, rev, state)
            dest = folders[node]["name"] if node else "Home"
            flash(f"{len(ids)} {'file' if len(ids) == 1 else 'files'} moved to {dest}.")
            return redirect(url_for("dashboard", folder=node or "root"), 303)
        marks = state[cmd]
        intent = request.form.get("intent")
        if intent not in (None, "add", "remove") or (len(ids) > 1 and not intent):
            abort(400)
        enabled = intent == "add" if intent else ids[0] not in marks
        for doc in ids:
            if enabled:
                marks[doc] = True
            else:
                marks.pop(doc, None)
        save(v, uid, rev, state)
        if request.form.get("from_menu") == "yes":
            return jsonify(mark=cmd, enabled=enabled)
        return redirect(url_for("detail", d=ids[0]), 303)
    abort(400)


def preview_kind(filename):
    e = Path(filename).suffix.lower()[1:]
    if e in CATEGORIES["Images"]:
        return "image"
    if e == "pdf":
        return "pdf"
    if e in TEXT or e == "txt":
        return "text"
    if e in OFFICE or e in OPEN:
        return "office"
    if e in MEDIA:
        return "video" if e == "mp4" else "audio"
    return ""


def checked(v, uid, d, n):
    version, obj = v.download(uid, d, n)
    data = read_bytes(obj)
    if hashlib.sha256(data).hexdigest() != version["sha256"]:
        raise Problem("File verification failed.", 502)
    return version, data


def excerpt(data, ext):
    text = []
    length = 0

    def add(t):
        nonlocal length
        if t.strip() and length < 9000 and len(text) < 1500:
            word = t.strip()[: 9000 - length]
            text.append(word)
            length += len(word)

    def reject(*args):
        raise ValueError

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            paths = (
                ["content.xml"]
                if ext in OPEN
                else ["word/document.xml"]
                if ext == "docx"
                else ["ppt/slides/slide1.xml"]
                if ext == "pptx"
                else ["xl/sharedStrings.xml", "xl/worksheets/sheet1.xml"]
            )
            for path in paths:
                if (
                    path not in z.namelist()
                    or z.getinfo(path).file_size > 3 * 1024 * 1024
                ):
                    continue
                parser = expat.ParserCreate()
                parser.StartDoctypeDeclHandler = reject
                parser.EntityDeclHandler = reject
                parser.CharacterDataHandler = add
                parser.Parse(z.read(path), True)
                if text:
                    break
    except (ValueError, expat.ExpatError, zipfile.BadZipFile, KeyError, OSError):
        return ""
    return " ".join(text)


def embedded_cover(data):
    # Read only known thumbnail entries. Ignore untrusted paths and metadata.
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for name in (
                "docProps/thumbnail.jpeg",
                "docProps/thumbnail.jpg",
                "docProps/thumbnail.png",
                "Thumbnails/thumbnail.png",
            ):
                if name not in z.namelist() or z.getinfo(name).file_size > 1024 * 1024:
                    continue
                with Image.open(
                    io.BytesIO(z.read(name)), formats=["JPEG", "PNG"]
                ) as img:
                    if img.width * img.height > 4000000:
                        continue
                    img.thumbnail((144, 144), Image.Resampling.LANCZOS)
                    clean = ImageOps.exif_transpose(img).convert("RGBA")
                    clean.info.clear()
                    out = io.BytesIO()
                    clean.save(out, "PNG")
                    return out.getvalue()
    except (
        ValueError,
        KeyError,
        zipfile.BadZipFile,
        OSError,
        Image.DecompressionBombError,
    ):
        pass
    return None


def preview(v, d, n, thumb=False):
    item, content = checked(v, g.user["user_id"], d, n)
    kind = preview_kind(item["filename"])
    ext = Path(item["filename"]).suffix.lower()[1:]
    if thumb and kind == "office":
        cover = embedded_cover(content)
        if cover:
            return send_file(
                io.BytesIO(cover),
                mimetype="image/png",
                download_name="cover.png",
                etag=False,
                max_age=0,
            )
        return jsonify(text=excerpt(content, ext))
    if thumb and kind != "image":
        abort(404)
    if kind == "image":
        try:
            with Image.open(io.BytesIO(content)) as img:
                if img.width * img.height > 16000000:
                    abort(413)
                side = 132 if thumb else 1600
                img.thumbnail((side, side), Image.Resampling.LANCZOS)
                clean = ImageOps.exif_transpose(img).convert("RGBA")
                clean.info.clear()
                out = io.BytesIO()
                clean.save(out, "PNG")
                content = out.getvalue()
                mime = "image/png"
        except (OSError, ValueError, Image.DecompressionBombError):
            abort(415)
    elif kind == "pdf":
        mime = "application/pdf"
    elif kind in ("video", "audio"):
        mime = MEDIA[ext]
    elif kind in ("text", "office"):
        text = (
            excerpt(content, ext)
            if kind == "office"
            else content[:16000].decode("utf-8-sig", errors="replace")
        )
        return jsonify(
            text=text or "No text excerpt available. Download the original to view it."
        )
    else:
        abort(415)
    return send_file(
        io.BytesIO(content),
        mimetype=mime,
        as_attachment=False,
        download_name="preview." + ("png" if kind == "image" else ext),
        conditional=True,
        etag=False,
        max_age=0,
    )


def install(app, v):
    app.jinja_env.filters["myt"] = myt
    app.jinja_env.globals.update(preview_kind=preview_kind)
    app.add_url_rule("/organise", "organise", lambda: organise(v), methods=["POST"])

    @app.get("/files/<d>/<int:n>/preview")
    def inline_file(d, n):
        return preview(v, d, n)

    @app.get("/files/<d>/<int:n>/thumbnail")
    def thumbnail(d, n):
        return preview(v, d, n, True)

    @app.post("/files/<d>/<int:n>/verify")
    def verify_version(d, n):
        checked(v, g.user["user_id"], d, n)
        flash(f"Version {n} matches its saved SHA-256 checksum.")
        return redirect(url_for("detail", d=d), 303)

    @app.get("/bin")
    def recycle():
        rows = [m for m in v.owned(g.user["user_id"]) if m["deleted"]]
        return render_template(
            "recycle.html",
            rows=sorted(rows, key=lambda m: m["updated"], reverse=True),
            total=sum(int(x["size"]) for x in rows),
        )

    @app.post("/bin/<d>/recover")
    def recover(d):
        rev = request.form.get("rev", type=int)
        if not rev:
            abort(400)
        v.recover(g.user["user_id"], d, rev)
        flash("File recovered and verified. Share it again to grant access.")
        return redirect(url_for("detail", d=d), 303)

    @app.context_processor
    def extras():
        if g.get("showing_error") or request.endpoint != "detail" or not g.get("user"):
            return {}
        uid = g.user["user_id"]
        _, state = prefs(v, uid)
        return {"personal": state, "directory": directory(state["folders"])}


def upload_batch(v, validate):
    uid = g.user["user_id"]
    files = request.files.getlist("file")
    if len(files) != 1:
        raise Problem(
            "Send one file per request. Use the upload panel for batch uploads."
        )
    folder = request.form.get("folder", "")
    if folder:
        path_of(prefs(v, uid)[1]["folders"], folder)
    doc = v.upload(uid, *validate(files[0]), folder=folder)
    return jsonify(id=doc, placed=True), 201
