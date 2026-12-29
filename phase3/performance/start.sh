#!/usr/bin/env bash
# From the existing phase3 directory. Default is read-only.
set -euo pipefail
cd "$(dirname "$0")"
export PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1
p="$(cygpath -u "${LOCALAPPDATA:?}")/CloudVault/env-phase3/Scripts/python.exe"
test -x "$p" || { echo 'Existing Phase 3 Python environment missing.'; exit 1; }
mode="${1:-plan}"
case "$mode" in
    recover) exec "$p" runner.py recover ;;
    measure|plan) ;;
    *) echo 'Choose plan, measure or recover.'; exit 2 ;;
esac
"$p" -c 'import awscrt; assert awscrt.__version__=="0.38.3"'
"$p" -m pip check
"$p" -c 'import win32crypt, awscrt, boto3; assert boto3.__version__=="1.45.8"'
"$p" -m unittest discover -s . -p 'test_*.py' -v
exec "$p" runner.py "$mode"
