"""Give each failure a safe way back. Never echo exception internals or re-read a rejected body."""

import re

from flask import g, jsonify, render_template, request, url_for


def inline():
    return (
        request.endpoint in {"upload", "batch_upload", "organise"}
        and request.headers.get("X-Vault-Feedback") == "1"
    )


def respond(code, message, known):
    g.showing_error = True
    endpoint = request.endpoint
    upload = endpoint in ("batch_upload", "upload")
    heading = {
        400: "Check your entry",
        401: "Sign in to continue",
        403: "Refresh this form",
        404: "This item is unavailable",
        405: "Open this page from Documents",
        409: "Review your changes",
        413: "This request is too large",
        415: "Choose a supported file",
        429: "Please wait a minute",
        500: "We could not finish that action",
        502: "We could not verify this file",
        503: "The service is temporarily unavailable",
        504: "The request timed out",
    }.get(code, "We could not finish that action")
    tips = {
        400: "Check the details and try again.",
        401: "Your session may have ended. Sign in to return to your workspace.",
        403: "This form is no longer valid. Open a fresh page before trying again.",
        404: "It may have been removed, or your access may have changed.",
        405: "Use the controls in your workspace to start again.",
        413: "Reduce the size of your request and try again.",
        415: "Choose a file from the supported list.",
        429: "Wait a minute before making another attempt.",
    }
    if not known:
        message = tips.get(
            code,
            "Check your documents before repeating any changes."
            if request.method == "POST"
            else "Try opening your workspace again in a moment.",
        )
    if endpoint == "dashboard" and code == 400:
        heading, message = (
            "Check your filters",
            "Clear the filters and use a search of up to 120 characters.",
        )
    if endpoint == "selected" and code in (400, 413):
        heading, message = (
            "Review your ZIP selection",
            "Choose up to 8 different files totalling 20 MiB or less. Download larger selections in smaller groups.",
        )
    if upload and code in (400, 415):
        heading = "Choose another file"
    if upload and code == 413:
        heading = "File too large"
        if not known:
            message = "Choose a file up to 10 MiB. JSON files can be up to 2 MiB. Compress the file or export a smaller copy."
    if code >= 500 and upload:
        heading, message = (
            "Upload unconfirmed",
            "Check Documents and version history before uploading again. Your file may already be saved.",
        )
    if inline():
        return jsonify(message=message, heading=heading, reference=g.ref), code
    # Use only trusted local GET routes. A large POST can fail before g.user is loaded.
    href, label = "/", "Back to documents"
    doc = (request.view_args or {}).get("d", "")
    if code == 401 or endpoint == "login":
        href, label = "/login", "Sign in"
    elif endpoint == "join":
        href, label = "/join", "Return to registration"
    elif endpoint == "recover":
        href, label = "/bin", "Back to recycle bin"
    elif endpoint == "dashboard" and code == 400:
        label = "Clear filters"
    elif (
        endpoint in ("change", "verify_version", "download", "inline_file")
        and code != 404
        and re.fullmatch("[0-9a-f]{32}", doc)
    ):
        href, label = url_for("detail", d=doc), "Review document"
    elif upload and code in (400, 413, 415):
        # No guessed document ID or folder when the multipart body was rejected.
        label = "Back to documents"
    return render_template(
        "error.html",
        heading=heading,
        message=message,
        code=code,
        href=href,
        label=label,
    ), code
