#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
unset PYTHONPATH
export PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1
p="$(cygpath -u "${LOCALAPPDATA:?}")/CloudVault/env-phase3/Scripts/python.exe"
test -x "$p" || { echo 'Existing Phase 3 environment missing.'; exit 1; }
"$p" -m unittest discover -s . -p 'test_*.py' -v
if [[ "${1:-run}" == test ]]; then exit 0; fi
exec "$p" confirm.py
