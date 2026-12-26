"""Run locally on the intended host. Input is never printed."""
import getpass, json, os, pathlib, sys
p=pathlib.Path(os.environ.get("YANDEX_RECEIPTS_CREDENTIALS", pathlib.Path(__file__).resolve().parent/"credentials.json"))
if p.exists():
    sys.exit("Credentials already exist; do not overwrite automatically.")
email=input("Yandex email address: ").strip()
password=getpass.getpass("Yandex application password: ")
if not email or not password: sys.exit("Both values are required.")
fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
with os.fdopen(fd,"w") as f: json.dump({"email":email,"app_password":password},f)
print("Credentials saved locally with permission 0600.")
