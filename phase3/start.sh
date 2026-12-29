#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
export PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1 AWS_EC2_METADATA_DISABLED=true
export AWS_CONFIG_FILE=/dev/null AWS_SHARED_CREDENTIALS_FILE=/dev/null
unset AWS_PROFILE AWS_DEFAULT_PROFILE AWS_SESSION_TOKEN AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_ENDPOINT_URL
case "${MSYSTEM:-}" in
 MINGW*|UCRT*|MSYS*)
    envdir="$(cygpath -u "${LOCALAPPDATA:?}")/CloudVault/env-phase3"
    if [[ ! -x "$envdir/Scripts/python.exe" ]]; then py -3.13 -m venv "$envdir"; fi
    pybin="$envdir/Scripts/python.exe"
    export AWS_CONFIG_FILE=NUL AWS_SHARED_CREDENTIALS_FILE=NUL
    ;;
 *)
    if [[ ! -x .venv/bin/python ]]; then python3 -m venv .venv; fi
    pybin=.venv/bin/python
    ;;
esac
"$pybin" -m pip install --disable-pip-version-check --only-binary=:all: -r requirements-local.txt
"$pybin" -m pip check
"$pybin" scripts/verify.py "$@"
if [[ " $* " != *" --verify-only "* ]]; then
    "$pybin" run_local.py
fi
