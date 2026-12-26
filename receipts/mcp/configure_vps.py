"""Interactive setup; executed only by the dedicated VPS user."""
import getpass
import json
import os
from pathlib import Path
import re
import subprocess
import sys

STATE=Path("/var/lib/yandex-receipts-mcp")
APP=Path("/opt/yandex-receipts-mcp")
CREDS=STATE/"credentials.json"
KEY=STATE/"runtime.key"
PROFILES=STATE/"profiles"

def create_secret(path, text):
    fd=os.open(path, os.O_CREAT|os.O_EXCL|os.O_WRONLY, 0o600)
    with os.fdopen(fd,"w") as f: f.write(text)

if not sys.stdin.isatty():
    sys.exit("Run this configuration from an interactive terminal.")
os.environ["YANDEX_RECEIPTS_CREDENTIALS"]=str(CREDS)
os.umask(0o077)
if not CREDS.exists():
    email=input("Адрес Яндекс Почты: ").strip()
    password=getpass.getpass("Пароль приложения Яндекс: ").strip()
    if not email or not password: sys.exit("Нужны адрес и пароль приложения.")
    create_secret(CREDS,json.dumps({"email":email,"app_password":password}))

# Verify live mailbox login with a read-only SELECT; no message bodies are read.
try:
    import server
    with server.mailbox(): pass
except Exception:
    sys.exit("IMAP-вход не прошёл. Проверьте пароль и разрешения IMAP; файл сохранён локально, не публикуйте его.")
print("IMAP: вход и открытие INBOX только на чтение прошли.")

if not KEY.exists():
    key=getpass.getpass("OpenAI runtime API key (Tunnels Read + Use): ").strip()
    if not key: sys.exit("Нужен ограниченный runtime key.")
    create_secret(KEY,key)

tunnel_id=input("Идентификатор личного туннеля (tunnel_...): ").strip()
if not re.fullmatch(r"tunnel_[A-Za-z0-9_-]+",tunnel_id):
    sys.exit("Некорректный tunnel ID.")
PROFILES.mkdir(mode=0o700,exist_ok=True)
subprocess.run([str(APP/"tunnel-client"),"init","--sample","sample_mcp_stdio_local",
 "--profile","yandex-receipts","--profile-dir",str(PROFILES),"--tunnel-id",tunnel_id,
 "--mcp-command",f"{APP}/.venv/bin/python -B {APP}/server.py",
 "--control-plane-api-key-ref",f"file:{KEY}","--health-listen-addr","127.0.0.1:18765"],check=True)
subprocess.run([str(APP/"tunnel-client"),"doctor","--profile","yandex-receipts","--profile-dir",str(PROFILES),"--explain"],check=True)
print("Профиль подготовлен. Запустите отдельную службу.")
