"""Bounded self-service accounts. Never persist raw passwords."""

import hashlib
import os
import re
import time
from flask import flash, redirect, render_template, request, session, g
from werkzeug.security import generate_password_hash, check_password_hash
from botocore.exceptions import ClientError

LIMIT_USERS = 5
MAX_BYTES = 50 * 1024**2
MAX_WRITES = 100
IDLE = 1800
RUN = os.environ.get("CLOUDVAULT_WORKSPACE", "local")
PREFIX = "SELF#" + RUN + "#"
COHORT = "CSC3074-JAN2027"


# Existing signups are accepted only for an explicitly selected prior member.
# The original user record, enabled flag, password and document owner ID are retained.
PRIOR_ID = os.environ.get("CLOUDVAULT_PREVIOUS_MEMBER", "")


def original_id(login):
    return "MEMBER#" + hashlib.sha256(login.strip().casefold().encode()).hexdigest()


def previous(row):
    return bool(
        row
        and PRIOR_ID
        and row.get("user_id") == PRIOR_ID
        and row.get("login")
        and original_id(row["login"]) == PRIOR_ID
        and row.get("enabled") is True
        and "assessment_run" not in row
    )


def eligible(row):
    if previous(row):
        return True

    return bool(
        row
        and row.get("enabled") is True
        and row.get("assessment_run") == RUN
        and row.get("assessment") == COHORT
    )


def member_id(login):
    return PREFIX + "USER#" + login


def active(session_data, user, now):
    return bool(
        user
        and 0 <= now - session_data.get("last_seen", -IDLE) < IDLE
        and session_data.get("generation") == int(user.get("generation", 0))
    )


def begin(user):
    session.clear()
    session.permanent = True
    session.update(
        uid=user["user_id"],
        last_seen=int(time.time()),
        generation=int(user.get("generation", 0)),
    )


def reserve_upload(vault, uid, amount):
    """Count every attempted S3 write once. Never rely on a delayed index."""
    from .store import enc, key, Problem

    try:
        vault.db.update_item(
            TableName=vault.d,
            Key=enc(key("ALLOWANCE#" + RUN + "#" + uid, "V4")),
            UpdateExpression="ADD spent_bytes :size, writes_used :one",
            ConditionExpression="(attribute_not_exists(spent_bytes) OR spent_bytes <= :prior) AND (attribute_not_exists(writes_used) OR writes_used < :cap)",
            ExpressionAttributeValues=enc(
                {
                    ":size": amount,
                    ":prior": MAX_BYTES - amount,
                    ":cap": MAX_WRITES,
                    ":one": 1,
                }
            ),
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        raise Problem(
            "Upload allowance reached. Existing documents are still available.", 409
        ) from exc


def enrol(vault, login, password):
    from .store import enc, Problem

    if not vault.reserve_login("SIGNUP#" + RUN):
        raise Problem("Please wait a minute before creating another account.", 429)
    row = dict(
        user_id=member_id(login),
        name=login,
        login=login,
        enabled=True,
        assessment=COHORT,
        assessment_run=RUN,
        generation=0,
        password_hash=generate_password_hash(password, method="scrypt"),
    )
    # Atomic cross-instance limit, unique username, protected original accounts.
    try:
        vault.db.transact_write_items(
            TransactItems=[
                {
                    "ConditionCheck": dict(
                        TableName=vault.u,
                        Key=enc({"user_id": "LOGIN#" + login}),
                        ConditionExpression="attribute_not_exists(user_id)",
                    )
                },
                {
                    "ConditionCheck": dict(
                        TableName=vault.u,
                        Key=enc({"user_id": original_id(login)}),
                        ConditionExpression="attribute_not_exists(user_id)",
                    )
                },
                {
                    "Put": dict(
                        TableName=vault.u,
                        Item=enc(row),
                        ConditionExpression="attribute_not_exists(user_id)",
                    )
                },
                {
                    "Update": dict(
                        TableName=vault.u,
                        Key=enc({"user_id": PREFIX + "SLOTS"}),
                        UpdateExpression="ADD registered :one",
                        ConditionExpression="attribute_not_exists(registered) OR registered < :limit",
                        ExpressionAttributeValues=enc(
                            {":one": 1, ":limit": LIMIT_USERS}
                        ),
                    )
                },
            ]
        )
    except vault.db.exceptions.TransactionCanceledException as exc:
        slots = vault.get(vault.u, {"user_id": PREFIX + "SLOTS"}) or {}
        if int(slots.get("registered", 0)) >= LIMIT_USERS:
            raise Problem(
                "This workspace is full. Existing members can still sign in.", 409
            ) from exc
        if any(
            r.get("Code") == "ConditionalCheckFailed"
            for r in exc.response.get("CancellationReasons", [])
        ):
            raise Problem(
                "That username is unavailable. Choose another or sign in.", 409
            ) from exc
        raise Problem("Account creation interrupted. Try again shortly.", 503) from exc
    return row


def change(vault, row, current, password):
    from .store import enc, Problem

    uid = row["user_id"]
    if not vault.reserve_login(uid):
        raise Problem("Too many attempts. Please wait one minute.", 429)
    if (
        not current
        or len(current) > 256
        or not check_password_hash(row["password_hash"], current)
    ):
        raise Problem("Check your current password.", 400)
    if current == password:
        raise Problem("Choose a different new password.", 400)
    condition = "password_hash=:old AND #enabled=:yes"
    values = {
        ":new": generate_password_hash(password, method="scrypt"),
        ":old": row["password_hash"],
        ":one": 1,
        ":yes": True,
    }
    if previous(row):
        condition += " AND attribute_not_exists(assessment_run) AND #login=:login"
        values[":login"] = row["login"]
        names = {"#enabled": "enabled", "#login": "login"}
    else:
        condition += " AND assessment_run=:run AND assessment=:cohort"
        values.update({":run": RUN, ":cohort": COHORT})
        names = {"#enabled": "enabled"}
    try:
        vault.db.update_item(
            TableName=vault.u,
            Key=enc({"user_id": uid}),
            UpdateExpression="SET password_hash=:new ADD generation :one",
            ConditionExpression=condition,
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=enc(values),
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        raise Problem("Account details changed. Sign in again.", 409) from exc


def enable(app, vault):
    from .store import Problem, key

    if not app.config["OFFLINE"] and not re.fullmatch(r"[0-9a-f]{16}", RUN):
        raise RuntimeError("Missing workspace identity")

    def page(joining, error=None):
        usage = (
            {}
            if joining
            else (
                vault.get(
                    vault.d, key("ALLOWANCE#" + RUN + "#" + g.user["user_id"], "V4")
                )
                or {}
            )
        )
        return render_template(
            "account.html",
            joining=joining,
            error=error,
            used=int(usage.get("spent_bytes", 0)) / 1024**2,
            writes=int(usage.get("writes_used", 0)),
            allowance=MAX_BYTES // 1024**2,
            write_limit=MAX_WRITES,
        )

    @app.route("/join", methods=["GET", "POST"])
    @app.route("/account", methods=["GET", "POST"], endpoint="account")
    def join():
        joining = request.endpoint == "join"
        if joining and g.user:
            return redirect("/")
        if request.method == "GET":
            return page(joining)
        password = request.form.get("password", "")
        login = request.form.get("login", "").strip().lower()
        try:
            if joining and (
                not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{2,23}", login)
                or login
                in {"admin", "assessor", "presenter", "support", "mycloudvault"}
            ):
                raise Problem("Choose an available username of 3–24 characters.")
            if not (15 <= len(password) <= 128 and password.strip()):
                raise Problem("Use a password of 15–128 characters.")
            if password != request.form.get("confirm"):
                raise Problem("The passwords do not match.")
            if joining:
                enrol(vault, login, password)
                message = "Account created. Sign in to open your files."
            else:
                change(vault, g.user, request.form.get("current", ""), password)
                message = "Password changed. Sign in with your new password."
        except Problem as exc:
            return page(joining, str(exc)), exc.status
        session.clear()
        flash(message)
        return redirect("/login", 303)
