#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
unset PYTHONPATH PYTHONHOME DEBUG PWDEBUG
export PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1
base="$(cygpath -u "${LOCALAPPDATA:?}")/CloudVault"
p="$base/env-phase3/Scripts/python.exe"
test -x "$p" || { echo 'Phase 3 Python environment not found.'; exit 1; }
mode="${1:-plan}"
case "$mode" in
    local) exec "$p" device.py ;;
    recover) exec "$p" runner.py recover ;;
    test|plan|open|check) ;;
    *) echo 'Choose local, test, check, plan, open or recover.'; exit 2 ;;
esac
"$p" -m pip check
"$p" -c 'import win32crypt, awscrt, boto3; assert boto3.__version__=="1.45.8" and awscrt.__version__=="0.38.3"'
"$p" -m unittest discover -s . -p 'test_*.py' -v
if [[ "$mode" == test ]]; then exit 0; fi
ui="$base/resilience-ui-156"
if [[ ! -d "$ui/playwright" ]]; then
    "$p" -m pip install --disable-pip-version-check --only-binary=:all: --target "$ui" "playwright==1.56.0"
fi
export PYTHONPATH="$(cygpath -w "$ui")"
if [[ "$mode" == check || "$mode" == open ]]; then
    "$p" load_check.py
    "$p" edge_check.py
    if [[ "$mode" == check ]]; then exit 0; fi
fi
exec "$p" runner.py "$mode"
