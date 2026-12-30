"""Local SQLite storage. The EC2 archive continues to use app.store.Vault."""

import hashlib
import io
import json
import sqlite3
import time
import unicodedata
import uuid
from contextlib import contextmanager

from werkzeug.security import generate_password_hash

from .naming import allocate
from .store import Problem, check, conflict, now

_SCHEMA = """
CREATE TABLE IF NOT EXISTS workspace_prefs(uid TEXT PRIMARY KEY,seq INTEGER NOT NULL,payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS file_events(id INTEGER PRIMARY KEY,doc_id TEXT NOT NULL,at TEXT NOT NULL,label TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS event_document ON file_events(doc_id,id);
CREATE TABLE IF NOT EXISTS users (
 user_id TEXT PRIMARY KEY, login TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
 password_hash TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
 window INTEGER NOT NULL DEFAULT -1, attempts INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS documents (
 doc_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES users,
 title TEXT NOT NULL, current_version INTEGER NOT NULL, latest_version INTEGER NOT NULL,
 revision INTEGER NOT NULL, updated TEXT NOT NULL, deleted INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS versions (
 doc_id TEXT NOT NULL REFERENCES documents, number INTEGER NOT NULL,
 filename TEXT NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL,
 created TEXT NOT NULL, mime TEXT NOT NULL, content BLOB NOT NULL,
 PRIMARY KEY(doc_id,number));
CREATE TABLE IF NOT EXISTS shares (
 doc_id TEXT NOT NULL REFERENCES documents, recipient_id TEXT NOT NULL REFERENCES users,
 PRIMARY KEY(doc_id,recipient_id));
CREATE INDEX IF NOT EXISTS by_owner ON documents(owner_id);
CREATE INDEX IF NOT EXISTS by_recipient ON shares(recipient_id);
"""
_VISIBLE = """
SELECT d.*,v.filename,v.size FROM documents d JOIN versions v
 ON d.doc_id=v.doc_id AND d.current_version=v.number
WHERE d.deleted=0 AND (d.owner_id=:uid OR EXISTS
 (SELECT 1 FROM shares s WHERE s.doc_id=d.doc_id AND s.recipient_id=:uid))
"""


class Stream(io.BytesIO):
    def iter_chunks(self, chunk_size):
        while block := self.read(chunk_size):
            yield block


def folded(value):
    return unicodedata.normalize("NFC", value).casefold()


def account(c, field, value):
    row = c.execute("SELECT * FROM users WHERE " + field + "=?", (value,)).fetchone()
    return dict(row) if row else None


def visible(c, uid, d, owner=False, rev=None):
    row = c.execute(_VISIBLE + " AND d.doc_id=:doc", {"uid": uid, "doc": d}).fetchone()
    check(row and (not owner or row["owner_id"] == uid))
    if rev is not None and rev != row["revision"]:
        raise conflict()
    return dict(row)


def content(c, d, n):
    check(1 <= n <= 999999999)
    row = c.execute(
        "SELECT * FROM versions WHERE doc_id=? AND number=?", (d, n)
    ).fetchone()
    check(row)
    info = dict(row)
    data = info.pop("content")
    if len(data) != info["size"] or hashlib.sha256(data).hexdigest() != info["sha256"]:
        raise Problem("File verification failed. This version was not opened.", 502)
    return info, data


class DiskVault:
    def __init__(self, path):
        self.path = path
        with self.db() as c:
            c.executescript(_SCHEMA)

    @contextmanager
    def db(self, writing=False):
        c = sqlite3.connect(self.path, timeout=8)
        try:
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA foreign_keys=ON")
            with c:
                c.execute("BEGIN IMMEDIATE" if writing else "BEGIN")
                yield c
        except sqlite3.Error as exc:
            raise Problem(
                "Device storage is unavailable. Check disk space and permissions.", 503
            ) from exc
        finally:
            c.close()

    def count(self):
        with self.db() as c:
            return c.execute("SELECT count(*) FROM users").fetchone()[0]

    def create_user(self, login, name, password):
        uid = uuid.uuid4().hex
        hashed = generate_password_hash(password, method="scrypt")
        with self.db(True) as c:
            if c.execute("SELECT count(*) FROM users").fetchone()[0] >= 2:
                raise Problem("This workspace already has two accounts.", 409)
            if account(c, "login", login):
                raise Problem("This username is taken.", 409)
            c.execute(
                "INSERT INTO users(user_id,login,name,password_hash) VALUES(?,?,?,?)",
                (uid, login, name, hashed),
            )
        return uid

    def lookup(self, login):
        with self.db() as c:
            return account(c, "login", login.strip().casefold())

    def user(self, uid):
        with self.db() as c:
            return account(c, "user_id", uid)

    def reserve_login(self, uid):
        minute = int(time.time() // 60)
        with self.db(True) as c:
            return (
                c.execute(
                    """UPDATE users SET window=?, attempts=CASE WHEN window=? THEN attempts+1 ELSE 1 END
             WHERE user_id=? AND (window<? OR (window=? AND attempts<6))""",
                    (minute, minute, uid, minute, minute),
                ).rowcount
                == 1
            )

    def listing(self, uid, scope, search):
        q = folded(search.strip())
        with self.db() as c:
            rows = c.execute(
                _VISIBLE + " ORDER BY d.updated DESC,d.doc_id DESC", {"uid": uid}
            )
            return [
                dict(m)
                for m in rows
                if (scope == "all" or (scope == "mine") == (m["owner_id"] == uid))
                and q in folded(m["title"] + " " + m["filename"])
            ]

    def preferences(self, uid):
        with self.db() as c:
            r = c.execute(
                "SELECT seq,payload FROM workspace_prefs WHERE uid=?", (uid,)
            ).fetchone()
            return (r["seq"], json.loads(r["payload"])) if r else (0, {})

    def save_preferences(self, uid, seq, payload):
        with self.db(True) as c:
            r = c.execute(
                "SELECT seq FROM workspace_prefs WHERE uid=?", (uid,)
            ).fetchone()
            if (r["seq"] if r else 0) != seq:
                raise conflict()
            c.execute(
                "INSERT OR REPLACE INTO workspace_prefs VALUES(?,?,?)",
                (uid, seq + 1, payload),
            )

    def event(self, c, d, label):
        c.execute(
            "INSERT INTO file_events(doc_id,at,label) VALUES(?,?,?)", (d, now(), label)
        )

    def activity(self, uid, d):
        with self.db() as c:
            visible(c, uid, d, True)
            return [
                dict(x)
                for x in c.execute(
                    "SELECT at,label FROM file_events WHERE doc_id=? ORDER BY id DESC LIMIT 30",
                    (d,),
                )
            ]

    def owned(self, uid):
        with self.db() as c:
            return [
                dict(x)
                for x in c.execute(
                    "SELECT d.*,v.size,v.filename FROM documents d JOIN versions v ON v.doc_id=d.doc_id AND v.number=d.current_version WHERE d.owner_id=?",
                    (uid,),
                )
            ]

    def recover(self, uid, d, rev):
        with self.db(True) as c:
            row = c.execute(
                "SELECT * FROM documents WHERE doc_id=? AND owner_id=? AND deleted=1",
                (d, uid),
            ).fetchone()
            check(row)
            if row["revision"] != rev:
                raise conflict()
            content(c, d, row["current_version"])
            c.execute("DELETE FROM shares WHERE doc_id=?", (d,))
            c.execute(
                "UPDATE documents SET deleted=0,revision=revision+1,updated=? WHERE doc_id=?",
                (now(), d),
            )
            self.event(c, d, "Recovered privately and verified file integrity")

    def meta(self, uid, d):
        with self.db() as c:
            return visible(c, uid, d)

    def history(self, uid, d):
        with self.db() as c:
            visible(c, uid, d)
            return [
                dict(row)
                for row in c.execute(
                    """SELECT number,filename,size,created,sha256
              FROM versions WHERE doc_id=? ORDER BY number DESC""",
                    (d,),
                )
            ]

    def recipients(self, uid, d):
        with self.db() as c:
            visible(c, uid, d, True)
            return [
                dict(row)
                for row in c.execute(
                    """SELECT name,login FROM users
            JOIN shares ON recipient_id=user_id WHERE doc_id=? ORDER BY login""",
                    (d,),
                )
            ]

    def share(self, uid, d, login, revoke=False):
        with self.db(True) as c:
            visible(c, uid, d, True)
            other = account(c, "login", login.strip().casefold())
            if not other or other["user_id"] == uid or not (other["enabled"] or revoke):
                raise Problem("Choose another active workspace account.")
            sql = (
                "DELETE FROM shares WHERE doc_id=? AND recipient_id=?"
                if revoke
                else "INSERT OR IGNORE INTO shares VALUES(?,?)"
            )
            c.execute(sql, (d, other["user_id"]))
            self.event(
                c,
                d,
                ("Revoked access for @" if revoke else "Shared read-only with @")
                + other["login"],
            )

    def upload(self, uid, filename, data, mime, d=None, rev=None, *, folder=""):
        stamp = now()
        with self.db(True) as c:
            if d:
                m = visible(c, uid, d, True, rev)
                if rev is None:
                    raise conflict()
                n = m["latest_version"] + 1
                c.execute(
                    """UPDATE documents SET current_version=?,latest_version=?,
                revision=revision+1,updated=? WHERE doc_id=?""",
                    (n, n, stamp, d),
                )
            else:
                n = 1
                d = uuid.uuid4().hex
                pref = c.execute(
                    "SELECT seq,payload FROM workspace_prefs WHERE uid=?", (uid,)
                ).fetchone()
                state = json.loads(pref["payload"]) if pref else {}
                if folder and folder not in state.get("folders", {}):
                    raise Problem("Folder unavailable. Refresh and try again.", 409)
                rows = [
                    dict(r)
                    for r in c.execute(
                        "SELECT d.*,v.filename FROM documents d JOIN versions v ON d.doc_id=v.doc_id AND d.current_version=v.number WHERE d.owner_id=? AND d.deleted=0",
                        (uid,),
                    )
                ]
                filename = allocate(rows, state, folder, filename)
                if folder:
                    state.setdefault("place", {})[d] = folder
                    payload = json.dumps(
                        state, ensure_ascii=False, separators=(",", ":")
                    )
                    if len(payload.encode()) > 180000:
                        raise Problem("The folder list is full.")
                    c.execute(
                        "UPDATE workspace_prefs SET seq=seq+1,payload=? WHERE uid=?",
                        (payload, uid),
                    )
                c.execute(
                    "INSERT INTO documents VALUES(?,?,?,1,1,1,?,0)",
                    (d, uid, filename, stamp),
                )
            c.execute(
                "INSERT INTO versions VALUES(?,?,?,?,?,?,?,?)",
                (
                    d,
                    n,
                    filename,
                    len(data),
                    hashlib.sha256(data).hexdigest(),
                    stamp,
                    mime,
                    data,
                ),
            )
            self.event(c, d, f"Uploaded version {n}")
        return d

    def download(self, uid, d, n):
        with self.db() as c:
            visible(c, uid, d)
            info, data = content(c, d, n)
            return info, {"Body": Stream(data)}

    def edit(self, uid, d, rev, title=None, delete=False, restore=None):
        with self.db(True) as c:
            m = visible(c, uid, d, True, rev)
            if rev is None:
                raise conflict()
            if restore is not None:
                content(c, d, restore)
            elif delete:
                c.execute("DELETE FROM shares WHERE doc_id=?", (d,))
            elif not title:
                raise Problem("Enter a title.")
            c.execute(
                """UPDATE documents SET revision=revision+1,updated=?,deleted=?,
            title=?,current_version=? WHERE doc_id=?""",
                (
                    now(),
                    int(delete),
                    title or m["title"],
                    restore or m["current_version"],
                    d,
                ),
            )

            self.event(
                c,
                d,
                "Moved to recycle bin"
                if delete
                else f"Restored version {restore}"
                if restore
                else "Renamed document",
            )

    def ready(self):
        with self.db() as c:
            for table in ("documents", "versions", "shares"):
                c.execute("SELECT 1 FROM " + table + " LIMIT 1").fetchone()
