"""Launch the exact generated interface using only the existing local SQLite data adapter."""

import io
import os
import secrets
import shutil
import sys
import tarfile
import tempfile
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from bundle import HERE, bundle

from run_local import data_path


def make(path):
    directory = tempfile.TemporaryDirectory(prefix="mycloudvault-")
    base = Path(directory.name)
    with tarfile.open(fileobj=io.BytesIO(bundle())) as tar:
        tar.extractall(base, filter="data")
    shutil.copyfile(HERE / "device_store.py", base / "app" / "disk.py")
    spec = spec_from_file_location("explorer_device_app", base / "app" / "__init__.py")
    mod = module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    from explorer_device_app.disk import DiskVault
    from explorer_device_app.registration import enable

    v = DiskVault(path)
    a = mod.create_app(v, secrets.token_hex(32), local=True)
    a.extensions["source_directory"] = directory
    enable(a, v, lambda: v.count() < 2)
    return a


if __name__ == "__main__":
    if os.name != "nt":
        raise SystemExit("Use Windows Git Bash")
    import sqlite3
    from contextlib import closing

    path = data_path()
    backup = path.with_name("before-workspace.sqlite3")
    if path.exists() and not backup.exists():
        pending = backup.with_name("backup-" + secrets.token_hex(6) + ".tmp")
        try:
            with (
                closing(sqlite3.connect(path)) as source,
                closing(sqlite3.connect(pending)) as dest,
            ):
                source.backup(dest)
                if dest.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise RuntimeError("Backup failed. Stopping before schema changes.")
            pending.rename(backup)
            print("Saved a private pre-update backup beside your device workspace.")
        finally:
            pending.unlink(missing_ok=True)
    a = make(path)
    print("MyCloudVault   http://mycloudvault.localhost:5050", flush=True)
    print("Current device workspace. No AWS deployment.", flush=True)
    a.run(host="127.0.0.1", port=5050, debug=False, threaded=False, use_reloader=False)
