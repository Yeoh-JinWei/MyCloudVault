"""Local verification record suitable for student review. No paths or tracebacks in the JSON."""

import hashlib
import json
import logging
import os
import platform
import sys
import time
import unittest
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.build import build  # noqa: E402


def run():
    start = datetime.now(UTC)
    wall = time.monotonic()
    os.chdir(ROOT)
    logging.disable(logging.ERROR)
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"))

    class Result(unittest.TextTestResult):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.passed = []

        def addSuccess(self, t):
            super().addSuccess(t)
            self.passed.append(t.id())

    result = unittest.TextTestRunner(verbosity=2, resultclass=Result).run(suite)
    digest = build()[1]
    report = dict(
        context="Local emulator only",
        started_utc=start.isoformat(),
        seconds=round(time.monotonic() - wall, 3),
        platform=platform.system(),
        python=platform.python_version(),
        packages={n: version(n) for n in ["Flask", "moto", "boto3", "pillow"]},
        release_sha256=digest,
        template_sha256={
            n: hashlib.sha256((ROOT / "deploy" / n).read_bytes()).hexdigest()
            for n in ["compute.json", "data.json"]
        },
        tests=result.testsRun,
        passed=result.passed,
        failed=[t.id() for t, _ in result.errors + result.failures],
        skipped=[t.id() for t, _ in result.skipped],
    )
    if "--check-account" in sys.argv and result.wasSuccessful():
        from scripts.preflight import run as preflight

        print("Checking the named AWS profile using read-only calls.", flush=True)
        try:
            report["account"] = preflight()
        except (KeyError, ValueError, OSError, TypeError):
            report["account"] = {
                "blocked": "Unexpected service result. Review locally."
            }
        if report["account"].get("blocked"):
            print(report["account"]["blocked"])
    out = ROOT / "private" / ("check-" + start.strftime("%Y%m%d-%H%M%S-%f") + ".json")
    with out.open("x", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    print("Review before sharing:", out.relative_to(ROOT), flush=True)
    return 0 if result.wasSuccessful() and not result.skipped and result.testsRun else 1


if __name__ == "__main__":
    sys.exit(run())
