"""Run MyCloudVault on this computer, with accounts and documents saved outside Git."""

import os
import re
import secrets
import threading
from pathlib import Path

from flask import flash, g, redirect, render_template, request, session

from app import create_app
from app.disk import DiskVault
from app.store import Problem


def local_workspace(path):
    vault = DiskVault(path)
    app = create_app(vault, secrets.token_hex(32), local=True)
    invitations = [secrets.token_urlsafe(12) for _ in range(2 - vault.count())]
    lock = threading.Lock()
    app.jinja_env.globals.update(can_join=lambda: bool(invitations))

    @app.route("/join", methods=["GET", "POST"])
    def join():
        if g.user:
            return redirect("/")
        if not invitations:
            return redirect("/login")
        if request.method == "GET":
            return render_template("join.html")
        code = request.form.get("invitation", "").strip()
        name = request.form.get("name", "").strip()
        login = request.form.get("login", "").strip().lower()
        password = request.form.get("password", "")
        if (
            not name.isprintable()
            or not 1 <= len(name) <= 50
            or not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{2,31}", login)
        ):
            return render_template(
                "join.html", error="Enter a display name and a valid username."
            ), 400
        if (
            not 12 <= len(password) <= 256
            or not password.strip()
            or password != request.form.get("repeat")
        ):
            return render_template(
                "join.html",
                error="Enter the same password twice, using at least 12 characters.",
            ), 400
        with lock:
            match = next(
                (
                    i
                    for i in invitations
                    if code.isascii() and secrets.compare_digest(code, i)
                ),
                None,
            )
            if not match:
                return render_template(
                    "join.html",
                    error="Check your invitation code or ask for a new one.",
                ), 403
            try:
                vault.create_user(login, name, password)
            except Problem as exc:
                return render_template("join.html", error=str(exc)), exc.status
            invitations.remove(match)
        session.clear()
        flash("Account created. Sign in to open your documents.")
        return redirect("/login", 303)

    return app, invitations


def data_path():
    if os.name == "nt":
        base = Path(os.environ["LOCALAPPDATA"])
    else:
        base = Path.home() / ".local" / "share"
    if not base.is_absolute():
        raise RuntimeError("Local data folder unavailable")
    folder = base / "MyCloudVault"
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    return folder / "workspace.sqlite3"


if __name__ == "__main__":
    if os.name != "nt":
        os.umask(0o077)
    app, codes = local_workspace(data_path())
    print("\nMyCloudVault   http://mycloudvault.localhost:5050")
    print("Files are saved on this computer. Sign in again after a restart.")
    if codes:
        print(
            "Keep these single-use invitations private. Unused codes change on restart."
        )
        for i, code in enumerate(codes, 1):
            print(f"Invitation {i}  {code}")
        print("Select Create account on the sign-in page.")
    print(
        "If the named address is unavailable, open http://127.0.0.1:5050\n", flush=True
    )
    app.run(
        host="127.0.0.1", port=5050, debug=False, threaded=False, use_reloader=False
    )
