"""Check the release offline or rehearse in an isolated, temporary workspace."""

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = "4dc2bf34e30e6d5ceee0b724bf16edc135fe29a48fc27f498286cfd2921729ac"
COMPUTE = "f00ab5ff8198180f0c1df2a2616f691ae41e160e21b1e7752253ad9966e3c3f1"


def environment():
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(("AWS_", "PYTHON", "FLASK_"))
    }
    env.update(
        AWS_EC2_METADATA_DISABLED="true",
        AWS_CONFIG_FILE=os.devnull,
        AWS_SHARED_CREDENTIALS_FILE=os.devnull,
        PYTHONUTF8="1",
        PYTHONDONTWRITEBYTECODE="1",
    )
    return env


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def main():
    require(sys.argv[1:] in (["local"], ["check"]), "Choose check or local.")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT / "handover"))
    import bundle

    raw = bundle.bundle()
    compute = bundle.compute((ROOT / "deploy/compute.json").read_bytes()).encode()
    require(
        digest(raw) == APP,
        "Application hash differs. Check the build inputs and Python version.",
    )
    require(
        digest(compute) == COMPUTE
        and compute == (ROOT / "assessment/compute.json").read_bytes(),
        "Compute template mismatch.",
    )
    print("Handover application and effective compute template verified.", flush=True)
    with tempfile.TemporaryDirectory(prefix="mcv-") as tmp:
        base = Path(tmp)
        if sys.argv[1] == "local":
            import device

            app = device.make(base / "review.sqlite3")
            try:
                print(
                    "Temporary local workspace at http://mycloudvault.localhost:5050. Use non-sensitive files. Ctrl+C ends this session.",
                    flush=True,
                )
                app.run(
                    host="127.0.0.1",
                    port=5050,
                    debug=False,
                    threaded=False,
                    use_reloader=False,
                )
            finally:
                app.extensions["source_directory"].cleanup()
            return
        copy = base / "phase3"
        copy.mkdir()
        for f in ["app", "tests", "scripts", "deploy", "handover"]:
            for item in (ROOT / f).rglob("*"):
                if (
                    not item.is_file()
                    or item.is_symlink()
                    or "__pycache__" in item.parts
                    or item.suffix
                    not in {".py", ".sh", ".svg", ".css", ".html", ".js", ".json", ".md"}
                ):
                    continue
                dest = copy / item.relative_to(ROOT)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(item.read_bytes().replace(b"\r\n", b"\n"))
        for n in [
            "requirements.txt",
            "requirements-local.txt",
            "run_local.py",
            "install.sh",
            "start.sh",
        ]:
            shutil.copyfile(ROOT / n, copy / n)
        for cwd, args in [
            (copy, ["scripts/verify.py", "--verify-only"]),
            (copy / "handover", ["-m", "unittest", "discover"]),
            (copy / "handover", ["load_check.py"]),
        ]:
            p = subprocess.run(
                [sys.executable, "-B", *args],
                cwd=cwd,
                env=environment(),
                capture_output=True,
            )
            if p.returncode:
                print((p.stdout + p.stderr).decode("utf-8", "replace")[-2200:])
                raise SystemExit("Review stopped. No cloud deployment.")
            if args[0] == "scripts/verify.py":
                import json

                record = json.loads(
                    next((copy / "private").glob("check-*.json")).read_bytes()
                )
                require(
                    record["tests"] == 33 and len(record["passed"]) == 33,
                    "Expected 33 base checks.",
                )
                print("Base checks passed (33). Temporary results only.", flush=True)
            elif args[0] == "-m":
                require(
                    b"Ran 108 tests" in p.stderr and p.stderr.rstrip().endswith(b"OK"),
                    "Expected 108 tests with no skips.",
                )
                print("Handover checks passed (108).", flush=True)
            else:
                import json

                result = json.loads((copy / "private/handover-load.json").read_bytes())
                require(
                    result["status"] == "LOAD_LOCAL_PASSED"
                    and sum(x["requests"] for x in result["stages"]) == 152
                    and not any(x["errors"] for x in result["stages"]),
                    "Load check incomplete.",
                )
                print("Local HTTP checks passed (152 requests).", flush=True)
    print("OFFLINE_REVIEW_PASSED", flush=True)


if __name__ == "__main__":
    main()
