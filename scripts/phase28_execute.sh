#!/usr/bin/env bash
# Run only after extracting the reviewed release. Local tools first; no AWS writes if lint fails.
set -euo pipefail
cd "$(dirname "$0")/.."
export AWS_PROFILE=cloudvault-personal AWS_DEFAULT_REGION=ap-southeast-2 AWS_PAGER='' PYTHONUTF8=1
mkdir -p evidence
VENV="/c/Users/Temp/AppData/Local/MyCloudVault/phase28-venv"
PY="$VENV/Scripts/python.exe"
# Authentication output must not enter evidence archive.
if ! aws sts get-caller-identity --profile "$AWS_PROFILE" --region "$AWS_DEFAULT_REGION" >/dev/null 2>&1; then
    aws login --profile "$AWS_PROFILE" --region "$AWS_DEFAULT_REGION"
fi
# Existing manifest forbids a second deployment. Allow safe cleanup-only recovery.
if [[ -f evidence/phase28-run.json ]]; then
    echo "[STOP] Earlier run manifest found. No second deployment authorised. See recovery instructions."
    exit 2
fi
LOG="evidence/phase28-run.txt"
rc=0
(
  set -e
  echo "=== WEEK 11 ARCHITECTURE PROOF: LOCAL VALIDATION FIRST ==="
  date -u
  if [[ ! -f "$PY" ]]; then py -3.13 -m venv "$VENV" || exit 1; fi
  "$PY" -m pip install --disable-pip-version-check --timeout 20 --retries 1 'Flask>=3.1,<4' 'cfn-lint>=1,<2' || exit 1
  "$PY" -m pip check || exit 1
  "$PY" -u scripts/phase28_poc.py --approve-one-dollar-poc
) 2>&1 | tee "$LOG" || rc=$?
# The script may stop before provisioning or return partial evidence. Collect whatever exists.
py -3.13 - <<'PY'
from pathlib import Path
import json, zipfile
p=Path('evidence')
with zipfile.ZipFile(p/'phase28-evidence.zip','w',zipfile.ZIP_DEFLATED) as z:
    for n in ('phase28-run.txt','phase28-results.json','phase28-requests.csv','phase28-watchdog.txt'):
        if (p/n).is_file():z.write(p/n,n)
if (p/'phase28-run.json').exists():
    m=json.loads((p/'phase28-run.json').read_text())
    print('Cleanup manifest status:', 'verified' if m.get('cleaned') else 'NOT VERIFIED - use cleanup-only immediately')
else:print('No deployment manifest created; provisioning did not begin.')
print('Upload evidence/phase28-evidence.zip (review first). Keep phase28-run.json local.')
PY
exit "$rc"
