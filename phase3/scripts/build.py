"""Build a deterministic application-only bundle. No AWS calls."""

import gzip
import hashlib
import io
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    [
        "install.sh",
        "requirements.txt",
        "app/__init__.py",
        "app/store.py",
        "app/runtime.py",
    ]
    + [
        "app/templates/" + i + ".html"
        for i in ("base", "dashboard", "detail", "error", "login")
    ]
    + ["app/static/" + i for i in ("folder.svg", "icons.svg", "mark.svg", "vault.css")]
)


def build():
    buffer = io.BytesIO()
    with (
        gzip.GzipFile(mode="wb", fileobj=buffer, mtime=0) as compressed,
        tarfile.open(
            mode="w", fileobj=compressed, format=tarfile.USTAR_FORMAT
        ) as archive,
    ):
        for name in sorted(FILES):
            source = ROOT / name
            if source.is_symlink() or not source.resolve().is_relative_to(ROOT):
                raise ValueError(name)
            data = source.read_bytes().replace(b"\r\n", b"\n")
            info = tarfile.TarInfo(name)
            info.mode = 0o755 if name == "install.sh" else 0o644
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    raw = buffer.getvalue()
    digest = hashlib.sha256(raw).hexdigest()
    path = ROOT / "private" / ("release-" + digest + ".tar.gz")
    path.parent.mkdir(exist_ok=True)
    if path.exists():
        if raw != path.read_bytes():
            raise ValueError("Conflicting release. Inspect before continuing.")
    else:
        with path.open("xb") as out:
            out.write(raw)
    return path, digest


if __name__ == "__main__":
    print(build()[0].name)
