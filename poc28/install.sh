#!/bin/bash
# Preparation only. Called by future approved Linux compute release; not by Phase 2.7.
set -euo pipefail
umask 022
: "${CLOUDVAULT_REGION:?}" "${CLOUDVAULT_BUCKET:?}" "${CLOUDVAULT_DOCUMENTS_TABLE:?}"
dnf install -y python3.11 python3.11-pip
id cloudvaultpoc >/dev/null 2>&1 || useradd --system --user-group --no-create-home --shell /sbin/nologin cloudvaultpoc
install -d -o cloudvaultpoc -g cloudvaultpoc -m 0700 /var/lib/cloudvault-poc
# Release bootstrap extracts these files into /opt/cloudvault; code is root-owned.
chmod 0755 /opt/cloudvault
python3.11 -m venv /opt/cloudvault/.venv
/opt/cloudvault/.venv/bin/pip install --disable-pip-version-check --timeout 15 --retries 2 -r /opt/cloudvault/requirements.txt
chmod 0644 /opt/cloudvault/probe.py /opt/cloudvault/app.py
install -d -m 0755 /etc/cloudvault
printf 'CLOUDVAULT_REGION=%s\nCLOUDVAULT_BUCKET=%s\nCLOUDVAULT_DOCUMENTS_TABLE=%s\n' "$CLOUDVAULT_REGION" "$CLOUDVAULT_BUCKET" "$CLOUDVAULT_DOCUMENTS_TABLE" > /etc/cloudvault/poc.env
cat > /etc/systemd/system/cloudvault-poc.service <<'EOF'
[Unit]
Description=CloudVault architecture proof only
After=network-online.target
Wants=network-online.target
[Service]
User=cloudvaultpoc
Group=cloudvaultpoc
WorkingDirectory=/opt/cloudvault
EnvironmentFile=/etc/cloudvault/poc.env
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStartPre=/opt/cloudvault/.venv/bin/python /opt/cloudvault/probe.py
ExecStart=/opt/cloudvault/.venv/bin/gunicorn --workers 2 --bind 0.0.0.0:8000 'app:create_app()'
Restart=no
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/var/lib/cloudvault-poc
[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now cloudvault-poc
