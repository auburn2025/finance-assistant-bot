"""Configure a separate private tunnel interactively as finance-mcp."""
import getpass
import os
from pathlib import Path
import re
import subprocess
import sys

APP = Path("/opt/finance-readonly-mcp")
STATE = Path("/var/lib/finance-readonly-mcp")
KEY = STATE / "runtime/runtime.key"
PROFILES = STATE / "profiles"

if not sys.stdin.isatty() or os.getuid() == 0:
    sys.exit("Run interactively as the dedicated finance-mcp user.")
os.umask(0o077)
tunnel_id = input("ID отдельного личного туннеля (tunnel_...): ").strip()
if not re.fullmatch(r"tunnel_[A-Za-z0-9_-]+", tunnel_id):
    sys.exit("Invalid tunnel ID.")
if not KEY.exists():
    key = getpass.getpass("Отдельный OpenAI runtime key (Tunnels Read + Use): ").strip()
    if not key:
        sys.exit("Runtime key required.")
    fd = os.open(KEY, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key)
subprocess.run([str(APP / "tunnel-client"), "init", "--sample", "sample_mcp_stdio_local",
                "--profile", "finance-readonly", "--profile-dir", str(PROFILES),
                "--tunnel-id", tunnel_id,
                "--mcp-command", f"{APP}/.venv/bin/python -B {APP}/server.py",
                "--control-plane-api-key-ref", f"file:{KEY}",
                "--health-listen-addr", "127.0.0.1:18766"], check=True)
subprocess.run([str(APP / "tunnel-client"), "doctor", "--profile", "finance-readonly",
                "--profile-dir", str(PROFILES), "--explain"], check=True)
print("Private profile prepared. Enable the separate service only after approval.")
