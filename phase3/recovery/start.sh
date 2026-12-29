#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
unset PYTHONPATH
export PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1
p="$(cygpath -u "${LOCALAPPDATA:?}")/CloudVault/env-phase3/Scripts/python.exe"
test -x "$p" || { echo 'Original Phase 3 environment missing.'; exit 1; }
mode="${1:-plan}"
case "$mode" in
  cleanup|bill) exec "$p" restore.py "$mode" ;;
  test|plan|run) ;;
  *) echo 'Choose test, plan, run, cleanup or bill.'; exit 2 ;;
esac
"$p" -m pip check
"$p" -c 'import boto3,awscrt; assert boto3.__version__=="1.45.8" and awscrt.__version__=="0.38.3"'
"$p" -m unittest discover -s . -p 'test_*.py' -v
if [[ "$mode" == test ]]; then exit 0; fi
exec "$p" restore.py "$mode"
