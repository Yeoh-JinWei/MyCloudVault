"""Export allowlisted evidence only. Never archive the private directory."""

import json
import os
import zipfile
from hashlib import sha256
from pathlib import Path

HERE = Path(__file__).resolve().parent


def archive(root):
    file = root / "resilience-result.json"
    if not file.exists():
        return
    result = json.loads(file.read_text(encoding="utf-8"))
    if not result.get("cleanup"):
        return
    target = root / "CloudVault_Resilience_Evidence.zip"
    temporary = target.with_suffix(".part")
    inputs = [file]
    inputs.extend(root / "resilience-samples" / f"T06{k}.csv" for k in "AB")
    seen = {x["file"]: x["sha256"] for x in result.get("screenshots", [])}
    for name in [
        "owner-dashboard",
        "owner-detail",
        "recipient-dashboard",
        "recipient-detail",
    ]:
        shot = root / "resilience-ui" / (name + ".png")
        if (
            shot.name in seen
            and shot.is_file()
            and sha256(shot.read_bytes()).hexdigest() == seen[shot.name]
        ):
            inputs.append(shot)
    with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as z:
        for path in inputs:
            if (
                path.is_file()
                and not path.is_symlink()
                and path.resolve().is_relative_to(root.resolve())
            ):
                z.write(path, path.relative_to(root))
    os.replace(temporary, target)
    print("Review before sharing: phase3/private/" + target.name)


if __name__ == "__main__":
    archive(HERE.parent / "private")
