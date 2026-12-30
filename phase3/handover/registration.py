"""Password-based sign-up for the IP-restricted workspace."""

import hashlib
import re

from flask import flash, g, redirect, render_template, request, session
from werkzeug.security import generate_password_hash

from .store import Problem, Vault, enc


def hashed(value):
    return hashlib.sha256(value.encode()).hexdigest()


class JoinVault(Vault):
    def lookup(self, login):
        login = login.strip().casefold()
        return super().lookup(login) or self.user("MEMBER#" + hashed(login))

    def create_user(self, login, name, password):
        # One shared registration allowance across all instances, separate from logins.
        if not self.reserve_login("REGISTRATION"):
            raise Problem(
                "Too many registration attempts. Wait a minute and try again.", 429
            )
        member = dict(
            user_id="MEMBER#" + hashed(login),
            name=name,
            login=login,
            enabled=True,
            password_hash=generate_password_hash(password, method="scrypt"),
        )
        # No overwrite of legacy LOGIN# mappings or existing MEMBER# records.
        changes = [
            {
                "ConditionCheck": dict(
                    TableName=self.u,
                    Key=enc({"user_id": "LOGIN#" + login}),
                    ConditionExpression="attribute_not_exists(user_id)",
                )
            },
            {
                "Put": dict(
                    TableName=self.u,
                    Item=enc(member),
                    ConditionExpression="attribute_not_exists(user_id)",
                )
            },
        ]
        try:
            self.db.transact_write_items(TransactItems=changes)
        except self.db.exceptions.TransactionCanceledException as exc:
            if self.lookup(login):
                raise Problem(
                    "This username is taken. Sign in or choose another.", 409
                ) from exc
            raise Problem(
                "We could not create the account. Try again shortly.", 503
            ) from exc
        return member["user_id"]


def enable(app, vault, available=lambda: True):
    app.jinja_env.globals.update(can_join=available)

    @app.route("/join", methods=["GET", "POST"])
    def join():
        if g.user:
            return redirect("/")
        if request.method == "GET":
            return render_template("join.html")
        name = request.form.get("name", "").strip()
        login = request.form.get("login", "").strip().lower()
        password = request.form.get("password", "")
        if not (
            1 <= len(name) <= 50
            and name.isprintable()
            and re.fullmatch(r"[a-z0-9][a-z0-9_.-]{2,31}", login)
        ):
            return render_template(
                "join.html", error="Enter a display name and a valid username."
            ), 400
        if not (
            12 <= len(password) <= 256
            and password.strip()
            and password == request.form.get("repeat")
        ):
            return render_template(
                "join.html",
                error="Enter the same password twice, using at least 12 characters.",
            ), 400
        try:
            vault.create_user(login, name, password)
        except Problem as exc:
            return render_template("join.html", error=str(exc)), exc.status
        session.clear()
        flash("Account created. Sign in to open your documents.")
        return redirect("/login", 303)
