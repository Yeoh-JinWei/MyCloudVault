#!/usr/bin/env bash
# Optional one-time real local commit and private GitHub repository. No AWS operations.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ -f docs/CloudVault_Architecture_and_Design_v1.9.pdf && -f infrastructure/compute.json ]] || { echo '[ERROR] Install v1.9 first.'; exit 1; }
root=$(pwd -P)
if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    [[ "$(cd "$(git rev-parse --show-toplevel)" && pwd -P)" == "$root" ]] || { echo '[STOP] Parent Git worktree detected; do not initialise inside it automatically.'; exit 1; }
    if git rev-parse --verify HEAD >/dev/null 2>&1 || [[ -n "$(git remote)" ]] || ! git diff --cached --quiet; then
        echo '[STOP] Existing commits, remotes or staged changes detected. Review history before pushing; no automatic change made.'; exit 1
    fi
fi
# Keep generated/private records out of Git by default. Explicit allowlist below.
touch .gitignore
for p in '.local-backups/' 'docs-backup-*/' 'evidence/' '.venv*/' 'venv/' '__pycache__/' '*.pyc' '.env' '.env.*' '*.pem' '*.key' '*.pfx' '*.p12' 'preflight-*.txt' 'mycloudvault-diagnostics.txt' '*.zip' '*.tar.gz' 'docs/archive/' 'docs/*Checkpoint*' 'docs/*SHA256*' 'docs/*Audit*' 'docs/*AUDIT*' 'docs/*LOG.md' 'docs/HANDOVER.md' 'docs/PROJECT_STATE.md' 'docs/*EVIDENCE*' 'docs/LECTURER_*'; do
    grep -qxF "$p" .gitignore || printf '\n%s\n' "$p" >> .gitignore
done
files=(.gitignore infrastructure/compute.json infrastructure/data.json infrastructure/foundation-proof.json infrastructure/poc-compute.json infrastructure/poc-data.json poc28/app.py poc28/probe.py poc28/install.sh poc28/requirements.txt poc/app.py poc/probe.py poc/install.sh poc/requirements.txt scripts/phase26_check.py scripts/phase27_foundation.py scripts/phase28_poc.py scripts/phase28_execute.sh scripts/build_poc_release.py scripts/qa_reconcile.py scripts/week11_git_init.sh tests/test_phase26.py tests/test_phase27.py tests/test_phase28.py docs/REQUIREMENTS_AND_DATA_DESIGN.md docs/CloudVault_Architecture_and_Design_v1.9.docx docs/CloudVault_Architecture_and_Design_v1.9.pdf)
for p in "${files[@]}"; do [[ -f "$p" && ! -L "$p" ]] || { echo "[STOP] Missing or linked file: $p"; exit 1; }; done
# Narrow detection of obvious key material; not a complete secret scanner. The human review remains mandatory.
for p in "${files[@]}"; do
  case "$p" in *.docx|*.pdf|scripts/week11_git_init.sh) continue;; esac
  if grep -Eq -e '-----BEGIN ([A-Z ]+ )?PRIVATE KEY-----|(^|[^A-Z0-9])(AKIA|ASIA)[A-Z0-9]{16}([^A-Z0-9]|$)|https://[^ ]*signin\.aws\.amazon\.com/v1/authorize' -- "$p" 2>/dev/null; then
      echo "[STOP] Possible credential material in $p"; exit 1
  fi
done
printf '%s\n' 'The following curated files are proposed for a PRIVATE repository (no raw AWS logs, manifests, backups or credentials):' "${files[@]}"
read -r -p 'Review the files and confirm you want a private GitHub repo and genuine current-date commit. Type PRIVATE to continue: ' consent
[[ "$consent" == PRIVATE ]] || { echo 'No commit or remote creation performed.'; exit 0; }
if ! command -v gh >/dev/null 2>&1; then
    if [[ -x '/c/Program Files/GitHub CLI/gh.exe' ]]; then export PATH="/c/Program Files/GitHub CLI:$PATH"; else
      echo 'Installing GitHub CLI via winget...'
      command -v winget.exe >/dev/null || { echo '[STOP] Install GitHub CLI from https://cli.github.com/ and rerun.'; exit 1; }
      winget.exe install --id GitHub.cli --exact --source winget --accept-package-agreements --accept-source-agreements
      export PATH="/c/Program Files/GitHub CLI:$PATH"
    fi
fi
command -v gh >/dev/null || { echo '[STOP] GitHub CLI not visible; reopen Git Bash and rerun.'; exit 1; }
if ! gh auth status --hostname github.com >/dev/null 2>&1; then gh auth login --hostname github.com --git-protocol https --web; fi
owner=$(gh api user --jq '.login')
[[ "$owner" =~ ^[a-zA-Z0-9-]+$ ]] || { echo '[STOP] Invalid GitHub account'; exit 1; }
if gh repo view "$owner/MyCloudVault" >/dev/null 2>&1; then echo '[STOP] Repository already exists; will not overwrite or push automatically.'; exit 1; fi
if ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then git init -b main; fi
if [[ -z "$(git config user.name || true)" ]]; then read -r -p 'Your Git author name: ' name; [[ -n "$name" ]]; git config --local user.name "$name"; fi
if [[ -z "$(git config user.email || true)" ]]; then read -r -p 'Your Git commit email (GitHub noreply address recommended): ' email; [[ -n "$email" ]]; git config --local user.email "$email"; fi
# No broad git add; do not add raw evidence or local operational files.
git add -- "${files[@]}"
git diff --cached --stat
printf '\nReview the staged file list. The documents include the project domain, design and sanitised evidence; no personal identity has been prefilled.\n'
read -r -p 'Type COMMIT to record the baseline and push it to a newly created PRIVATE repository: ' consent
[[ "$consent" == COMMIT ]] || { echo 'Stopped before commit/push; staged files remain for local review.'; exit 0; }
git commit -m 'Record Week 11 architecture baseline v1.9 and reviewed proof code (AI-assisted)'
gh auth setup-git --hostname github.com
# Create private explicitly. Verify visibility before pushing, no force push.
gh repo create "$owner/MyCloudVault" --private --source=. --remote=origin
[[ "$(gh repo view "$owner/MyCloudVault" --json isPrivate --jq .isPrivate)" == true ]] || { echo '[STOP] Private visibility not verified; no push.'; exit 1; }
git push -u origin HEAD
printf '\nVerified repository details:\n'; gh repo view "$owner/MyCloudVault" --json url,visibility --jq '.url + " | " + .visibility'
git log -1 --format='Commit: %h | %aI | %s'
echo 'Keep the link private until authorised marker access is arranged. No AWS resources changed.'
