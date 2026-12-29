#!/usr/bin/env bash
# From the existing phase3 directory. The default mode is read-only for AWS.
set -euo pipefail
cd "$(dirname "$0")"
export PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1
unset PYTHONPATH
base="$(cygpath -u "${LOCALAPPDATA:?}")/CloudVault"
p="$base/env-phase3/Scripts/python.exe"
test -x "$p" || { echo 'Existing Phase 3 Python environment missing.'; exit 1; }
mode="${1:-plan}"
run_and_pack() {
    local rc=0
    "$p" runner.py "$1" || rc=$?
    "$p" pack_results.py || echo 'Archive unavailable. Keep the original JSON.'
    exit "$rc"
}
case "$mode" in
    recover) run_and_pack recover ;;
    measure|plan|test) ;;
    *) echo 'Choose test, plan, measure or recover.'; exit 2 ;;
esac
"$p" -m pip check
"$p" -c 'import win32crypt, awscrt, boto3; assert boto3.__version__=="1.45.8" and awscrt.__version__=="0.38.3"'
"$p" -m unittest discover -s . -p 'test_*.py' -v
if [[ "$mode" == test ]]; then exit 0; fi
if [[ "$mode" == plan ]]; then exec "$p" runner.py plan; fi
# The UI dependency is kept separate from the verified Phase 3 environment.
ui="$base/resilience-ui-156"
if [[ ! -d "$ui/playwright" ]]; then
    "$p" -m pip install --disable-pip-version-check --only-binary=:all: --target "$ui" "playwright==1.56.0" || echo 'Optional Edge automation unavailable. Continuing with HTTP evidence.'
fi
if [[ -d "$ui/playwright" ]]; then export PYTHONPATH="$(cygpath -w "$ui")"; fi
run_and_pack measure
