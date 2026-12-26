#!/bin/sh
# Fresh installation of the private read-only Mail Receipts MCP on a systemd VPS.
# Pass the verified, official tunnel-client executable as the optional first argument.
set -eu
[ "$(id -u)" -eq 0 ] || { echo "Run as root/sudo"; exit 1; }
APP=/opt/yandex-receipts-mcp
STATE=/var/lib/yandex-receipts-mcp
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if systemctl is-active --quiet yandex-receipts-tunnel.service; then
    echo "Existing service is active. Back up code and follow the documented controlled update procedure."
    exit 1
fi
if ! getent group yandex-mcp >/dev/null; then groupadd --system yandex-mcp; fi
if ! id yandex-mcp >/dev/null 2>&1; then
    useradd --system --gid yandex-mcp --home-dir "$STATE" --shell /usr/sbin/nologin yandex-mcp
fi
install -d -o root -g yandex-mcp -m 0750 "$APP"
install -d -o yandex-mcp -g yandex-mcp -m 0700 "$STATE" "$STATE/profiles" "$STATE/poll" "$STATE/gmail-poll" "$STATE/spool"
for f in server.py test_server.py requirements.txt configure_gmail.py configure_vps.py set_credentials.py README.md; do
    install -o root -g yandex-mcp -m 0640 "$HERE/$f" "$APP/$f"
done
install -o root -g yandex-mcp -m 0750 "$HERE/configure.sh" "$APP/configure.sh"
if [ "$#" -ge 1 ]; then
    [ -x "$1" ] || { echo "Verified tunnel-client executable required"; exit 1; }
    install -o root -g yandex-mcp -m 0750 "$1" "$APP/tunnel-client"
fi
if [ ! -x "$APP/.venv/bin/python" ]; then python3 -m venv "$APP/.venv"; fi
"$APP/.venv/bin/python" -m pip install -r "$APP/requirements.txt"
(cd "$APP"; runuser -u yandex-mcp -- env PYTHONDONTWRITEBYTECODE=1 "$APP/.venv/bin/python" -B -m unittest -q)
install -m 0644 "$HERE/yandex-receipts-tunnel.service" /etc/systemd/system/yandex-receipts-tunnel.service
systemctl daemon-reload
echo "Parser installed. Set up Yandex/Gmail credentials and the private tunnel as described in README.md; service not started."
if [ ! -x "$APP/tunnel-client" ]; then echo "Install the verified official tunnel-client before configuring the ChatGPT tunnel."; fi
