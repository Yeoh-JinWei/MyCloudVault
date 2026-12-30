"""Local checkpoints for testing and handover. AWS cleanup records always fail closed."""

import json
import os
import secrets
import tempfile
import time
import traceback
from pathlib import Path


def write(path, data):
    # Exclusive temp files in the same directory keep readers on an intact record.
    # Retry only filesystem operations, never a browser or cloud operation.
    for delay in (0, 0.05, 0.15, 0.35, 0.75):
        if delay:
            time.sleep(delay)
        tmp = path.with_name(path.name + "." + secrets.token_hex(8) + ".tmp")
        created = False
        try:
            with tmp.open("x", encoding="utf-8") as f:
                created = True
                json.dump(data, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
            return
        except PermissionError:
            if delay == 0.75:
                raise
        finally:
            if created:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass


def diagnostic(exc):
    frame_list = [
        (Path(t.filename).name, t.name, t.lineno)
        for t in traceback.extract_tb(exc.__traceback__)
        if Path(t.filename).name
        in {"runner.py", "web.py", "records.py", "edge_check.py"}
    ]
    return {
        "type": type(exc).__name__,
        "errno": getattr(exc, "errno", None),
        "winerror": getattr(exc, "winerror", None),
        "frames": frame_list[-5:],
    }


def checkpoint(path, report):
    # Only the non-authoritative browser log may be deferred. The run journal,
    # watchdog, release validation and deletion proofs use strict writes instead.
    try:
        write(path, report)
    except OSError as exc:
        report["deferred_checkpoints"] = report.get("deferred_checkpoints", 0) + 1
        report["checkpoint_issue"] = diagnostic(exc)


def export(path, report):
    # The local report is the original. If the preferred copy is locked, choose
    # a fresh filename so OneDrive never has to release the previous copy.
    try:
        write(path, report)
        return path
    except OSError:
        alternate = path.with_name(path.stem + "-" + secrets.token_hex(5) + path.suffix)
        try:
            write(alternate, report)
            return alternate
        except OSError:
            return None


def probe(folder):
    # Prove the Windows profile can sustain repeated checkpoints before starting compute.
    with tempfile.TemporaryDirectory(prefix="handover-check-", dir=folder) as temp:
        target = Path(temp) / "check.json"
        for sequence in range(16):
            data = {"sequence": sequence}
            write(target, data)
            if json.loads(target.read_text(encoding="utf-8")) != data:
                raise OSError("Checkpoint readback failed")
