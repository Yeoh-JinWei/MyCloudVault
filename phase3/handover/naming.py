"""Per-owner, per-folder names. Never use an uploaded name as a storage key."""

import re
import unicodedata


def folded(name):
    return unicodedata.normalize("NFC", name).casefold()


def available(name, taken):
    if folded(name) not in taken:
        return name
    stem, dot, ext = name.rpartition(".")
    if not stem or not dot:
        stem, ext = name, ""
    else:
        ext = "." + ext
    match = re.fullmatch(r"(.+) \(([1-9][0-9]{0,7})\)", stem)
    start = 1
    if match:
        stem = match[1]
        start = int(match[2]) + 1
    for index in range(start, start + len(taken) + 1):
        tail = f" ({index})" + ext
        room = 150 - len(tail.encode("utf-8"))
        root = (
            stem.encode("utf-8")[: max(0, room)].decode("utf-8", "ignore").rstrip(" .")
        )
        candidate = (root or "File") + tail
        if folded(candidate) not in taken:
            return candidate
    raise ValueError("No free name")


def aliases(rows, locations):
    # Preserve saved titles. Older duplicate uploads get distinct list labels
    # without rewriting past versions, keys, permissions or hashes.
    rows = [r for r in rows if not r["deleted"]]
    used = {}
    for r in rows:
        loc = locations.get(r["doc_id"], "")
        used.setdefault(loc, set()).add(folded(r["title"]))
    labels = {}
    seen = set()
    for r in sorted(rows, key=lambda r: (r.get("created", r["updated"]), r["doc_id"])):
        d = r["doc_id"]
        loc = locations.get(d, "")
        pair = (loc, folded(r["title"]))
        if pair in seen:
            labels[d] = available(r["title"], used[loc])
            used[loc].add(folded(labels[d]))
        seen.add(pair)
    return used, labels


def allocate(rows, state, folder, filename):
    places = state.get("place", {})
    used, _ = aliases(rows, places)
    names = used.get(folder, set())
    for row in rows:
        if not row["deleted"] and places.get(row["doc_id"], "") == folder:
            names.add(folded(row["filename"]))
    return available(filename, names)
