#!/bin/bash
# Run by the EC2 template after release verification.
set -euo pipefail
umask 022
: "${CLOUDVAULT_REGION:?}" "${CLOUDVAULT_BUCKET:?}" "${CLOUDVAULT_SECRET_PARAMETER:?}"
cd /opt/cloudvault
dnf install -y python3.11 python3.11-pip
id cloudvault >/dev/null 2>&1 || useradd --system --user-group --no-create-home --shell /sbin/nologin cloudvault
chmod 0755 /opt/cloudvault
chmod -R a+rX app
python3.11 -m venv .venv
.venv/bin/python -m pip install --only-binary=:all: --disable-pip-version-check --timeout 20 --retries 2 -r requirements.txt
.venv/bin/python -m pip check
install -d -m 0755 /etc/cloudvault
: "${CLOUDVAULT_WORKSPACE:?}"
printf 'CLOUDVAULT_REGION=%s\nCLOUDVAULT_BUCKET=%s\nCLOUDVAULT_SECRET_PARAMETER=%s\n' "$CLOUDVAULT_REGION" "$CLOUDVAULT_BUCKET" "$CLOUDVAULT_SECRET_PARAMETER" > /etc/cloudvault/runtime.env
printf 'CLOUDVAULT_WORKSPACE=%s\n' "$CLOUDVAULT_WORKSPACE" >> /etc/cloudvault/runtime.env
printf 'CLOUDVAULT_PREVIOUS_MEMBER=%s\n' "${CLOUDVAULT_PREVIOUS_MEMBER:?}" >> /etc/cloudvault/runtime.env
cat > /etc/systemd/system/cloudvault.service <<'EOF'
[Unit]
Description=CloudVault application
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=300
StartLimitBurst=10
[Service]
User=cloudvault
Group=cloudvault
WorkingDirectory=/opt/cloudvault
EnvironmentFile=/etc/cloudvault/runtime.env
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=AWS_EC2_METADATA_V1_DISABLED=true
ExecStart=/opt/cloudvault/.venv/bin/gunicorn --workers 1 --worker-class gthread --threads 2 --keep-alive 75 --bind 0.0.0.0:8000 --timeout 60 'app.runtime:production()'
Restart=on-failure
RestartSec=10
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
UMask=0077
[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now cloudvault
