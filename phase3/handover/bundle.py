"""Produce the cloud release from the verified project without editing the source tree."""

import gzip
import io
import json
import sys
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))


def compute(base):
    spec = json.loads(base)
    policy = spec["Resources"]["RuntimeRole"]["Properties"]["Policies"][0][
        "PolicyDocument"
    ]["Statement"]
    table = {
        "Fn::Sub": "arn:${AWS::Partition}:dynamodb:${AWS::Region}:${AWS::AccountId}:table/cloudvault-users"
    }
    for action, keys in [
        ("PutItem", ["MEMBER#*"]),
        ("ConditionCheckItem", ["LOGIN#*"]),
    ]:
        policy.append(
            dict(
                Effect="Allow",
                Action=["dynamodb:" + action],
                Resource=table,
                Condition={
                    "ForAllValues:StringLike": {"dynamodb:LeadingKeys": keys},
                    "Null": {"dynamodb:LeadingKeys": "false"},
                    "ForAnyValue:StringEquals": {
                        "dynamodb:EnclosingOperation": "TransactWriteItems"
                    },
                },
            )
        )
    endpoint = spec["Resources"]["DdbEndpoint"]["Properties"]["PolicyDocument"][
        "Statement"
    ]
    # Only allow the same two extra transaction operations via this VPC endpoint.
    for rule in policy[-2:]:
        endpoint.append(dict(rule, Principal="*"))
    from copy import deepcopy

    alarm = deepcopy(spec["Resources"]["ErrorAlarm"])
    props = alarm["Properties"]
    props.update(
        MetricName="HTTPCode_ELB_5XX_Count",
        Threshold=1,
        EvaluationPeriods=1,
        TreatMissingData="notBreaching",
        Dimensions=[d for d in props["Dimensions"] if d["Name"] == "LoadBalancer"],
    )
    spec["Resources"]["LoadBalancerErrorAlarm"] = alarm
    return json.dumps(spec, separators=(",", ":"))


def bundle():
    from scripts.build import FILES

    data = {}
    for name in FILES:
        path = ROOT / name
        if path.is_symlink() or not path.resolve().is_relative_to(ROOT):
            raise ValueError("Invalid source")
        data[name] = path.read_bytes().replace(b"\r\n", b"\n")
    for name in ("registration.py", "join.html"):
        src = HERE / name
        if src.is_symlink() or src.resolve().parent != HERE:
            raise ValueError("Invalid source")
        target = (
            "app/templates/join.html" if name == "join.html" else "app/registration.py"
        )
        data[target] = src.read_bytes().replace(b"\r\n", b"\n")

    for name, target in {
        "feedback.py": "app/feedback.py",
        "error.html": "app/templates/error.html",
        "naming.py": "app/naming.py",
        "cloud_store.py": "app/store.py",
        "library_view.py": "app/library_view.py",
        "base.html": "app/templates/base.html",
        "detail.html": "app/templates/detail.html",
        "recycle.html": "app/templates/recycle.html",
        "workspace.js": "app/static/workspace.js",
        "formats.py": "app/formats.py",
        "explore.py": "app/explore.py",
        "dashboard.html": "app/templates/dashboard.html",
        "explorer.js": "app/static/explorer.js",
        "menu.js": "app/static/menu.js",
        "tiles.js": "app/static/tiles.js",
        "pdfjs.js": "app/static/pdfjs.js",
        "pdfworker.js": "app/static/pdfworker.js",
        "PDFJS_LICENSE.md": "app/static/PDFJS_LICENSE.md",
    }.items():
        data[target] = (HERE / name).read_bytes().replace(b"\r\n", b"\n")
    data["app/static/vault.css"] += b"\n" + (
        HERE / "explorer.css"
    ).read_bytes().replace(b"\r\n", b"\n")

    def edit(name, before, after):
        if data[name].count(before) != 1:
            raise ValueError("Unexpected source revision")
        data[name] = data[name].replace(before, after)

    edit(
        "app/__init__.py",
        b'not (local and request.endpoint == "join")',
        b'request.endpoint != "join"',
    )
    edit(
        "app/runtime.py",
        b"from .store import IO_ERRORS, Vault",
        b"from .store import IO_ERRORS\nfrom .registration import JoinVault as Vault, enable",
    )
    edit(
        "app/runtime.py",
        b"    app.logger.setLevel",
        b"    enable(app, vault)\n    app.logger.setLevel",
    )
    edit(
        "app/__init__.py",
        b'        raise Problem("Choose a TXT, PDF, JPG or PNG file.")',
        b"        from .formats import extra\n        return extra(name,ext,data)",
    )
    edit(
        "app/__init__.py",
        b"    return app\n",
        b"    from .explore import install\n    install(app,vault)\n    return app\n",
    )
    edit(
        "app/__init__.py",
        b"    return app\n",
        b'    from . import library_view\n    library_view.install(app,vault)\n    app.add_url_rule("/batch-upload","batch_upload",lambda:library_view.upload_batch(vault,validate),methods=["POST"])\n    return app\n',
    )
    edit(
        "app/__init__.py",
        b"        if not local and request.is_secure:",
        b'        if request.endpoint=="inline_file" and r.mimetype=="application/pdf":\n            r.headers["X-Frame-Options"]="SAMEORIGIN"\n            r.headers["Content-Security-Policy"]="frame-ancestors \'self\'; base-uri \'none\'; form-action \'none\'"\n        if not local and request.is_secure:',
    )
    edit(
        "app/__init__.py",
        b"            history=history,",
        b"            history=history,\n            events=vault.activity(uid,d) if own else [],",
    )
    edit(
        "app/__init__.py",
        b'        d = vault.upload(g.user["user_id"], *validate(f), d, revision() if d else None)',
        b'        if len(request.files.getlist("file"))!=1: raise Problem("Enable JavaScript to upload multiple files.")\n        d = vault.upload(g.user["user_id"], *validate(f), d, revision() if d else None)',
    )
    edit("app/__init__.py", b"Document removed.", b"Moved to recycle bin.")
    edit(
        "app/__init__.py",
        b'        return render_template("error.html", message=msg, code=code), code',
        b"        from .feedback import respond\n        return respond(code,msg,isinstance(e,Problem))",
    )
    edit(
        "app/__init__.py",
        b'        flash("File saved.")',
        b'        flash("File saved.")\n        from .feedback import inline\n        if inline(): return jsonify(id=d,placed=True),201',
    )
    edit(
        "app/__init__.py",
        b"Use a simple filename without paths or control characters.",
        b"Shorten the filename to 150 UTF-8 bytes or fewer. Avoid a leading dot, double dots, slashes and colons.",
    )
    edit(
        "app/__init__.py",
        b"The file exceeds 10 MiB.",
        b"Choose a file up to 10 MiB. Compress it or export a smaller copy.",
    )
    edit(
        "app/__init__.py",
        b'        raise Problem("The contents do not match an allowed file type.") from e',
        b'        reason = {".pdf":"Export a fresh PDF without scripts or embedded files.",".txt":"Save a plain UTF-8 text file without active content."}.get(ext,"Export a valid JPG or PNG with no more than 16 million pixels. Renaming a file does not change its format.")\n        raise Problem(reason) from e',
    )
    # Local object URLs only for temporary decoded media. Script policy stays same-origin.
    edit(
        "app/__init__.py",
        b"default-src 'self'; object-src",
        b"default-src 'self'; media-src 'self' blob:; object-src",
    )
    # Let the ALB (60 s idle timeout) retire idle connections first.
    edit(
        "install.sh",
        b"--worker-class gthread --threads 2 --bind",
        b"--worker-class gthread --threads 2 --keep-alive 75 --bind",
    )
    buf = io.BytesIO()
    with (
        gzip.GzipFile(mode="wb", fileobj=buf, mtime=0) as compressed,
        tarfile.open(mode="w", fileobj=compressed, format=tarfile.USTAR_FORMAT) as tar,
    ):
        for name, contents in sorted(data.items()):
            entry = tarfile.TarInfo(name)
            entry.mode = 0o755 if name == "install.sh" else 0o644
            entry.size = len(contents)
            tar.addfile(entry, io.BytesIO(contents))
    return buf.getvalue()
