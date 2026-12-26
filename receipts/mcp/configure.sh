#!/bin/sh
set -eu
cd /opt/yandex-receipts-mcp
runuser -u yandex-mcp -- env PYTHONDONTWRITEBYTECODE=1 YANDEX_RECEIPTS_CREDENTIALS=/var/lib/yandex-receipts-mcp/credentials.json .venv/bin/python -B configure_vps.py
systemctl enable --now yandex-receipts-tunnel.service
systemctl is-active yandex-receipts-tunnel.service
