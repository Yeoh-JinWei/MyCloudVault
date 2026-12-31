"""Sort and filter only documents already authorised by the storage layer."""

import hashlib
import io
import re
import unicodedata
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from flask import abort, g, render_template, request, send_file, url_for
from werkzeug.utils import secure_filename

from .formats import ACCEPT, CATEGORIES, EXTENSIONS, MIB
from .library_view import directory, path_of, prefs
from .naming import aliases, folded
from .store import Problem, read_bytes

ORDERS = {
    "name": "Name",
    "updated": "Date modified",
    "size": "Size",
    "type": "Type",
    "access": "Access",
}
DAYS = {
    "all": "Any date",
    "1": "Last 24 hours",
    "7": "Last 7 days",
    "30": "Last 30 days",
}
SIZES = {
    "all": "Any size",
    "small": "Under 1 MiB",
    "medium": "1 to 5 MiB",
    "large": "Over 5 MiB",
}


def natural(s):
    s = unicodedata.normalize("NFC", s).casefold()
    return tuple(int(x) if i % 2 else x for i, x in enumerate(re.split(r"(\d+)", s)))


def ext(m):
    return Path(m["filename"]).suffix[1:].casefold()


def ordered(docs, uid, args, clock):
    kind = args["kind"]
    cutoff = (
        clock - timedelta(days=int(args["days"])) if args["days"] != "all" else None
    )
    result = []
    for item in docs:
        if kind != "all" and ext(item) not in CATEGORIES.get(kind, (kind,)):
            continue
        n = int(item["size"])
        size = "small" if n < MIB else "medium" if n <= 5 * MIB else "large"
        if args["size"] not in ("all", size):
            continue
        if cutoff and datetime.fromisoformat(item["updated"]) < cutoff:
            continue
        result.append(item)
    result.sort(key=lambda m: (natural(m["title"]), m["doc_id"]))
    key = {
        "name": lambda m: natural(m["title"]),
        "type": ext,
        "size": lambda m: int(m["size"]),
        "updated": lambda m: datetime.fromisoformat(m["updated"]),
        "access": lambda m: m["owner_id"] != uid,
    }[args["sort"]]
    result.sort(key=key, reverse=args["order"] == "desc")
    return result


def dashboard(vault):
    args = {}
    for name, choices, default in [
        ("scope", ("all", "mine", "shared", "starred", "pinned"), "all"),
        ("sort", ORDERS, "updated"),
        ("order", ("asc", "desc"), "desc"),
        ("kind", ("all", *CATEGORIES, *EXTENSIONS), "all"),
        ("days", DAYS, "all"),
        ("size", SIZES, "all"),
        ("view", ("normal", "compact", "grid"), "normal"),
    ]:
        args[name] = request.args.get(name, default)
        if args[name] not in choices:
            abort(400)
    q = args["q"] = request.args.get("q", "").strip()
    if len(q) > 120:
        abort(400)
    uid = g.user["user_id"]
    _, personal = prefs(vault, uid)
    folders = personal["folders"]
    node = args["folder"] = request.args.get("folder", "")
    parent = "" if node == "root" else node
    trail = path_of(folders, parent)
    children = sorted(
        [(k, f["name"]) for k, f in folders.items() if f["parent"] == parent],
        key=lambda pair: natural(pair[1]),
    )
    scope = args["scope"]
    owned = vault.owned(uid)
    _, labels = aliases(owned, personal["place"])
    live = vault.listing(uid, "all", "")
    counts = {"all": len(live), "mine": 0, "shared": 0, "starred": 0, "pinned": 0}
    folder_totals = {}
    for item in live:
        doc = item["doc_id"]
        counts["mine" if item["owner_id"] == uid else "shared"] += 1
        counts["starred"] += int(doc in personal["stars"])
        counts["pinned"] += int(doc in personal["pins"])
        key = personal["place"].get(doc, "")
        folder_totals[key] = folder_totals.get(key, 0) + 1
    if scope in ("mine", "shared"):
        live = [r for r in live if (r["owner_id"] == uid) == (scope == "mine")]
    breakdown = {"Documents": 0, "Images": 0, "Media": 0, "Other": 0}
    for item in owned:
        if item["deleted"]:
            continue
        suffix = ext(item)
        group = next(
            (
                label
                for label in ("Images", "Media", "Documents")
                if suffix in CATEGORIES[label]
            ),
            "Other",
        )
        if suffix in CATEGORIES["Spreadsheets"] + CATEGORIES["Presentations"]:
            group = "Documents"
        breakdown[group] += int(item["size"])
    for item in live:
        if item["owner_id"] == uid and item["doc_id"] in labels:
            item["title"] = labels[item["doc_id"]]
    if q:
        live = [
            r for r in live if folded(q) in folded(r["title"] + " " + r["filename"])
        ]
    if scope in ("starred", "pinned"):
        marks = personal["stars" if scope == "starred" else "pins"]
        live = [m for m in live if m["doc_id"] in marks]
    if node:
        live = [m for m in live if personal["place"].get(m["doc_id"], "") == parent]
    docs = ordered(live, uid, args, datetime.now(UTC))
    if "sort" not in request.args and scope == "all" and not q:
        docs.sort(key=lambda m: m["doc_id"] not in personal["pins"])
    usage = sum(int(m["size"]) for m in owned if not m["deleted"])
    bins = sum(1 for m in owned if m["deleted"])
    count = len(docs)
    limit = 16 if args["view"] == "compact" else 8
    pages = max(1, (count + limit - 1) // limit)
    page = min(pages, max(1, request.args.get("page", 1, type=int)))

    def link(**kwargs):
        return url_for("dashboard", **{**args, **kwargs})

    def sort_link(col):
        first = "desc" if col in ("updated", "size") else "asc"
        direction = (
            first
            if args["sort"] != col
            else ("asc" if args["order"] == "desc" else "desc")
        )
        return link(sort=col, order=direction)

    return render_template(
        "dashboard.html",
        filters=args,
        personal=personal,
        trail=trail,
        children=children,
        folder=parent,
        directory=directory(folders),
        usage=usage,
        counts=counts,
        breakdown=breakdown,
        folder_totals=folder_totals,
        bins=bins,
        docs=docs[(page - 1) * limit : page * limit],
        count=count,
        page=page,
        pages=pages,
        link=link,
        sort_link=sort_link,
        sorts=ORDERS,
        categories=CATEGORIES,
        extensions=EXTENSIONS,
        days=DAYS,
        sizes=SIZES,
        filtered=bool(q or any(args[k] != "all" for k in ("days", "kind", "size"))),
        total=sum(int(m["size"]) for m in docs),
    )


def selected(vault):
    # The document ID and current version are both checked on the server.
    items = request.form.getlist("item")
    if not 1 <= len(items) <= 8 or len(items) != len(set(items)):
        raise Problem("Select between one and eight different files.")
    uid = g.user["user_id"]
    size = 0
    wanted = []
    for value in items:
        match = re.fullmatch(r"([0-9a-f]{32})-([1-9][0-9]{0,8})", value)
        if not match:
            abort(400)
        doc, number = match.groups()
        m = vault.meta(uid, doc)
        if int(number) != int(m["current_version"]):
            raise Problem(
                "A selected version changed. Refresh the list and select it again.", 409
            )
        size += int(m["size"])
        if size > 20 * MIB:
            raise Problem("Select up to 20 MiB at a time.", 413)
        wanted.append((doc, int(number), int(m["size"])))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as archive:
        for i, (doc, num, expected) in enumerate(wanted, 1):
            version, obj = vault.download(uid, doc, num)
            data = read_bytes(obj)
            if (
                len(data) != expected
                or hashlib.sha256(data).hexdigest() != version["sha256"]
            ):
                raise Problem("A selected file could not be verified.", 502)
            filename = version["filename"]
            if ext(version) not in EXTENSIONS:
                raise Problem("Unsupported file type in the selection.")
            stem = secure_filename(Path(filename).stem) or "Document"
            archive.writestr(f"{i:02d}-{stem}.{ext(version)}", data)
    buf.seek(0)
    return send_file(
        buf,
        mimetype="application/zip",
        as_attachment=True,
        download_name="MyCloudVault-files.zip",
        max_age=0,
    )


def install(app, vault):
    app.jinja_env.globals.update(accept_files=ACCEPT, file_groups=CATEGORIES)
    app.view_functions["dashboard"] = lambda: dashboard(vault)
    app.add_url_rule(
        "/download-selected", "selected", lambda: selected(vault), methods=["POST"]
    )
