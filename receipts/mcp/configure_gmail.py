"""One-time interactive Gmail setup. No secrets in command line, logs or stdout."""
import getpass
import imaplib
import json
import os
import re
import ssl
import sys
import tempfile
from pathlib import Path

TARGET=Path("/var/lib/yandex-receipts-mcp/gmail-credentials.json")


def all_mail(c):
    status, folders=c.list()
    if status!="OK":raise RuntimeError("IMAP list failed")
    for row in folders:
        if not isinstance(row,bytes):continue
        match=re.fullmatch(rb'\(([^)]*)\)\s+(?:"[^"]*"|NIL)\s+(.+)',row)
        if match and b"\\all" in match[1].lower().split():
            # LIST provides the already-quoted wire mailbox name; exclude control bytes.
            folder=match[2].decode("ascii")
            if re.fullmatch(r'"[^"\r\n]+"|[A-Za-z0-9._/-]+',folder):return folder
    raise RuntimeError("Gmail All Mail special-use folder unavailable")


def configure():
    if not sys.stdin.isatty():raise RuntimeError("Interactive terminal required")
    address=input("Gmail address: ").strip()
    if not re.fullmatch(r"[^\s@]+@(?:gmail|googlemail)\.com",address,re.I):
        raise RuntimeError("Enter a personal Gmail address")
    password="".join(getpass.getpass("Google app password (hidden): ").split())
    if not re.fullmatch(r"[A-Za-z0-9]{16}",password):
        raise RuntimeError("Expected 16 characters, not the Google account password")
    c=None
    try:
        c=imaplib.IMAP4_SSL("imap.gmail.com",993,ssl_context=ssl.create_default_context(),timeout=20)
        c.login(address,password)
        folder=all_mail(c)
        status,_=c.select(folder,readonly=True)
        if status!="OK":raise RuntimeError("read-only mailbox selection failed")
    except (OSError,imaplib.IMAP4.error,UnicodeError):
        raise RuntimeError("Gmail login/network unavailable; verify app password and account") from None
    finally:
        if c is not None:
            try:c.logout()
            except Exception:pass
    os.umask(0o077)
    temp=None
    try:
        with tempfile.NamedTemporaryFile(mode="w",dir=TARGET.parent,delete=False,encoding="utf-8") as f:
            temp=Path(f.name);json.dump({"email":address,"app_password":password,"mailbox":folder},f)
            f.flush();os.fsync(f.fileno())
        os.chmod(temp,0o600);os.replace(temp,TARGET)
        print("PASS: Gmail IMAP TLS login and All Mail read-only access verified. Credentials saved securely.")
    finally:
        if temp is not None and temp.exists():temp.unlink()


if __name__=="__main__":
    try:configure()
    except Exception as exc:
        # Only known, non-sensitive RuntimeError messages are printed.
        print("FAIL: "+str(exc) if isinstance(exc,RuntimeError) else "FAIL: Gmail setup could not finish.",file=sys.stderr)
        sys.exit(1)
