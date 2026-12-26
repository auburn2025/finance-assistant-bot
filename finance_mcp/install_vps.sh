#!/usr/bin/env bash
# Installs files only; starts no service and does not change the bot database.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Run as root" >&2; exit 1; }
[[ $# -eq 1 && -x "$1" ]] || { echo "Usage: sudo $0 /path/to/verified/tunnel-client" >&2; exit 1; }
src="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
app=/opt/finance-readonly-mcp
state=/var/lib/finance-readonly-mcp
for unit in finance-mcp-tunnel.service finance-mcp-export.service finance-mcp-export.timer; do
    if systemctl is-active --quiet "$unit"; then
        echo "Stop $unit before updating the installation." >&2; exit 1
    fi
done
getent group finance-mcp >/dev/null || groupadd --system finance-mcp
id finance-mcp >/dev/null 2>&1 || useradd --system --gid finance-mcp --home-dir "$state/runtime" --shell /usr/sbin/nologin finance-mcp
install -d -o root -g finance-mcp -m 0750 "$app" "$state" "$state/snapshot"
install -d -o finance-mcp -g finance-mcp -m 0700 "$state/runtime" "$state/profiles"
for f in server.py analytics.py categories.py snapshot.py test_finance_mcp.py requirements.txt configure_tunnel.py README.md; do
    install -o root -g finance-mcp -m 0640 "$src/$f" "$app/$f"
done
install -o root -g finance-mcp -m 0750 "$1" "$app/tunnel-client"
python3 -m venv "$app/.venv"
"$app/.venv/bin/python" -m pip install -r "$app/requirements.txt"
# Root owns the environment; the dedicated user may read/execute it, never write.
chgrp -hR finance-mcp "$app/.venv"
find "$app/.venv" -type d -exec chmod g+rx {} +
find "$app/.venv" -type f -exec chmod g+rX {} +
for unit in finance-mcp-tunnel.service finance-mcp-export.service finance-mcp-export.timer; do
    install -o root -g root -m 0644 "$src/$unit" "/etc/systemd/system/$unit"
done
systemctl daemon-reload
echo "Installed only. Configure the private tunnel and start units separately."
