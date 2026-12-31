"""Flask application factory. Local and EC2 runs must select their environment explicitly."""

import io
import re
import secrets
import threading
import time
import unicodedata
from datetime import timedelta
from pathlib import Path

from flask import (
    Flask,
    Response,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from PIL import Image
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

from .store import IO_ERRORS, Problem, read_bytes

LIMIT = 10 * 1024**2


def validate(f):
    name = unicodedata.normalize("NFC", f.filename or "")
    if (
        not name.strip()
        or len(name.encode()) > 150
        or name.startswith(".")
        or any(x in name for x in ("/", "\\", ":", ".."))
        or any(unicodedata.category(x).startswith("C") for x in name)
    ):
        raise Problem("Shorten the filename to 150 UTF-8 bytes or fewer. Avoid a leading dot, double dots, slashes and colons.")
    data = f.stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise Problem("Choose a file up to 10 MiB. Compress it or export a smaller copy.", 413)
    if not data:
        raise Problem("Choose a non-empty file.")
    ext = Path(name).suffix.lower()
    types = {
        ".txt": "text/plain",
        ".pdf": "application/pdf",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
    }
    if ext not in types:
        from .formats import extra
        return extra(name,ext,data)
    try:
        if ext == ".txt":
            txt = data.decode("utf-8-sig")
            if (
                "\x00" in txt
                or re.search(
                    r"<\s*(?:!doctype|html|script|iframe|svg|body|object|embed|form)\b",
                    txt,
                    re.IGNORECASE,
                )
                or txt.startswith("#!")
            ):
                raise ValueError
        elif ext == ".pdf":
            if (
                not data.startswith(b"%PDF-")
                or not data.rstrip().endswith(b"%%EOF")
                or re.search(
                    rb"/(?:JavaScript|JS|Launch|EmbeddedFile|OpenAction)\b", data
                )
            ):
                raise ValueError
        else:
            with Image.open(io.BytesIO(data), formats=["JPEG", "PNG"]) as im:
                if (
                    im.format != ("PNG" if ext == ".png" else "JPEG")
                    or im.width * im.height > 16000000
                ):
                    raise ValueError
                im.verify()
    except (ValueError, SyntaxError, OSError, Image.DecompressionBombError) as e:
        reason = {".pdf":"Export a fresh PDF without scripts or embedded files.",".txt":"Save a plain UTF-8 text file without active content."}.get(ext,"Export a valid JPG or PNG with no more than 16 million pixels. Renaming a file does not change its format.")
        raise Problem(reason) from e
    return name, data, types[ext]


def create_app(vault, secret, *, local=False, node=None):
    if not secret or len(secret) < 32:
        raise RuntimeError("Missing shared session key")
    from . import accounts
    app = Flask(__name__)
    app.config["OFFLINE"] = local
    accounts.enable(app, vault)
    app.config.update(
        SECRET_KEY=secret,
        MAX_CONTENT_LENGTH=LIMIT + 128 * 1024,
        MAX_FORM_PARTS=12,
        MAX_FORM_MEMORY_SIZE=256 * 1024,
        SESSION_COOKIE_NAME="cv-local" if local else "__Host-cloudvault",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=not local,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(minutes=30),
        SESSION_REFRESH_EACH_REQUEST=False,
    )
    if not local:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)
    node = node or secrets.token_hex(5)
    gate = threading.Lock()
    budget = [-1, 0]
    dummy = generate_password_hash(secrets.token_hex(24), method="scrypt")

    def csrf():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return session["csrf"]

    app.jinja_env.globals.update(csrf=csrf, offline=local)
    app.jinja_env.filters.update(
        file_size=lambda n: (
            f"{int(n) / 1048576:.1f} MiB"
            if n >= 1048576
            else f"{int(n) / 1024:.1f} KiB"
            if n >= 1024
            else f"{n} B"
        )
    )

    @app.before_request
    def guard():
        g.ref = secrets.token_hex(6)
        g.user = None
        if request.endpoint == "health":
            return
        if request.host.split(":")[0].lower() not in (
            ("localhost", "127.0.0.1", "mycloudvault.localhost")
            if local
            else ("app.mycloudvault.tech",)
        ):
            abort(400)
        if not local and not request.is_secure:
            abort(400)
        if request.endpoint == "static":
            return
        if request.method == "POST":
            token = request.form.get("csrf", "")
            if (
                not token.isascii()
                or not session.get("csrf")
                or not secrets.compare_digest(token, session["csrf"])
            ):
                abort(403)
        if session.get("uid"):
            user = vault.user(session["uid"])
            now = int(time.time())
            if accounts.active(session, user, now):
                g.user = user
                session["last_seen"] = now
            else:
                session.clear()
        if not g.user and request.endpoint not in {"login", "join"}:
            if request.path == "/" and request.method == "GET":
                return redirect(url_for("login"))
            abort(401)

    @app.after_request
    def finish(r):
        r.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; media-src 'self' blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
                "X-Request-ID": g.ref,
            }
        )
        if request.endpoint=="inline_file" and r.mimetype=="application/pdf":
            r.headers["X-Frame-Options"]="SAMEORIGIN"
            r.headers["Content-Security-Policy"]="frame-ancestors 'self'; base-uri 'none'; form-action 'none'"
        if not local and request.is_secure:
            r.headers["Strict-Transport-Security"] = "max-age=86400"
        if request.endpoint not in ("health", "static"):
            app.logger.info(
                "request %s %s %s", g.ref, request.endpoint or "unknown", r.status_code
            )
        return r

    @app.errorhandler(Exception)
    def error(e):
        if isinstance(e, HTTPException):
            code = e.code
            msg = {
                401: "Sign in again to continue.",
                403: "Your form expired. Reload and try again.",
                404: "We could not find this page.",
                413: "Upload a file up to 10 MiB.",
            }.get(code, "The request could not be processed.")
        elif isinstance(e, Problem):
            code, msg = e.status, str(e)
        else:
            code = 503 if isinstance(e, IO_ERRORS) else 500
            msg = (
                "Could not complete this request. Check your documents before retrying."
            )
            app.logger.error("failure %s %s", g.ref, type(e).__name__)
            if app.testing and code == 500:
                raise e
        from .feedback import respond
        return respond(code,msg,isinstance(e,Problem))

    @app.get("/health")
    def health():
        return jsonify(ready=True)

    @app.get("/diagnostics")
    def diagnostics():
        return jsonify(node=node)

    @app.get("/dependencies")
    def dependencies():
        if local and hasattr(vault, "ready"):
            vault.ready()
            return jsonify(storage=True, database=True, node=node)
        # Separate authorised probe. The ALB never probes shared services.
        # The request guard already read the Users table.
        vault.get(vault.d, {"doc_id": "_checks", "sk": "META"})
        vault.get(vault.s, {"recipient_id": g.user["user_id"], "doc_id": "_checks"})
        obj = vault.s3.get_object(
            Bucket=vault.bucket, Key="documents/_checks/ready.txt"
        )
        if read_bytes(obj) != b"cloudvault-ready-v1":
            raise Problem("Dependency check failed.", 503)
        return jsonify(storage=True, database=True, node=node)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if g.user:
            return redirect("/")
        if request.method == "GET":
            return render_template("login.html")
        login = request.form.get("login", "").strip().casefold()
        pwd = request.form.get("password", "")
        if not 0 < len(login) <= 80 or not 0 < len(pwd) <= 256:
            raise Problem("Check your username and password.")
        with gate:
            minute = int(time.time() // 60)
            if budget[0] != minute:
                budget[:] = [minute, 0]
            if budget[1] >= 30:
                raise Problem("Too many attempts. Please wait a minute.", 429)
            budget[1] += 1
        user = vault.lookup(login)
        if not vault.reserve_login(user["user_id"] if user else "ASSESSMENT_UNKNOWN"):
            raise Problem("Too many attempts. Please wait a minute.", 429)
        ok = check_password_hash(user["password_hash"] if user else dummy, pwd)
        if not ok or not user or not user.get("enabled"):
            return render_template(
                "login.html", error="Check your username and password."
            ), 401
        accounts.begin(user)
        return redirect("/", 303)

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect("/login", 303)

    @app.get("/")
    def dashboard():
        scope = request.args.get("scope", "all")
        if scope not in ("all", "mine", "shared"):
            abort(400)
        q = request.args.get("q", "").strip()
        if len(q) > 120:
            abort(400)
        docs = vault.listing(g.user["user_id"], scope, q)
        pages = max(1, (len(docs) + 7) // 8)
        page = min(pages, max(1, request.args.get("page", 1, type=int)))
        return render_template(
            "dashboard.html",
            docs=docs[8 * (page - 1) : 8 * page],
            q=q,
            scope=scope,
            count=len(docs),
            page=page,
            pages=pages,
        )

    def revision():
        rev = request.form.get("rev", type=int)
        if not rev or not 1 <= rev <= 999999999:
            raise Problem("Reload the page to get the latest revision.", 409)
        return rev

    @app.post("/upload")
    def upload():
        d = request.form.get("doc") or None
        f = request.files.get("file")
        if not f:
            raise Problem("Choose a file.")
        if d and not re.fullmatch("[a-f0-9]{32}", d):
            abort(400)
        if len(request.files.getlist("file"))!=1: raise Problem("Enable JavaScript to upload multiple files.")
        d = vault.upload(g.user["user_id"], *validate(f), d, revision() if d else None)
        flash("File saved.")
        from .feedback import inline
        if inline(): return jsonify(id=d,placed=True),201
        return redirect(url_for("detail", d=d), 303)

    @app.get("/documents/<d>")
    def detail(d):
        uid = g.user["user_id"]
        m = vault.meta(uid, d)
        own = m["owner_id"] == uid
        history = (
            vault.history(uid, d)
            if local and hasattr(vault, "history")
            else list(vault.query(vault.d, "doc_id", d, versions=True))
        )
        return render_template(
            "detail.html",
            m=m,
            own=own,
            history=history,
            events=vault.activity(uid,d) if own else [],
            recipients=list(vault.recipients(uid, d)) if own else [],
        )

    @app.post("/documents/<d>/<action>")
    def change(d, action):
        uid = g.user["user_id"]
        if action in ("share", "revoke"):
            name = request.form.get("recipient", "").strip()
            if not name or len(name) > 80:
                raise Problem("Enter a username.")
            vault.share(uid, d, name, action == "revoke")
        elif action == "delete":
            if request.form.get("confirm") != "yes":
                raise Problem("Confirm removal first.")
            vault.edit(uid, d, revision(), delete=True)
        elif action == "rename":
            title = request.form.get("title", "").strip()
            if not (1 <= len(title) <= 100) or not title.isprintable():
                raise Problem("Choose a title with 1–100 characters.")
            vault.edit(uid, d, revision(), title=title)
        elif action == "restore":
            n = request.form.get("number", type=int)
            if not n or not 1 <= n <= 999999999:
                abort(400)
            vault.edit(uid, d, revision(), restore=n)
        else:
            abort(404)
        flash(
            {
                "delete": "Moved to recycle bin.",
                "rename": "Title updated.",
                "share": "Read access granted.",
                "revoke": "Access revoked.",
                "restore": "Version restored and checksum verified.",
            }[action]
        )
        return redirect("/" if action == "delete" else url_for("detail", d=d), 303)

    @app.get("/documents/<d>/download/<int:n>")
    def download(d, n):
        v, obj = vault.download(g.user["user_id"], d, n)
        body = obj["Body"]

        def chunks():
            try:
                yield from body.iter_chunks(chunk_size=65536)
            finally:
                body.close()

        from urllib.parse import quote

        from werkzeug.http import dump_options_header
        from werkzeug.utils import secure_filename

        r = Response(chunks(), mimetype="application/octet-stream")
        r.call_on_close(body.close)
        r.content_length = int(v["size"])
        r.headers["Content-Disposition"] = dump_options_header(
            "attachment",
            {
                "filename": secure_filename(v["filename"]) or "document",
                "filename*": "UTF-8''" + quote(v["filename"], safe=""),
            },
        )
        r.headers["X-Checksum-SHA256"] = v["sha256"]
        return r

    from .explore import install
    install(app,vault)
    from . import library_view
    library_view.install(app,vault)
    app.add_url_rule("/batch-upload","batch_upload",lambda:library_view.upload_batch(vault,validate),methods=["POST"])
    return app
