"""Private allowlisted utility-mail poll. Its cursor/spool are independent of receipts."""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import importlib.util
import hashlib
import tempfile
import json
import os
from pathlib import Path
import re
import subprocess

try:
    from .poll_yandex import atomic_json, mailbox_response
    from .utility_parser import SENDERS, parse_message
except ImportError:
    from poll_yandex import atomic_json, mailbox_response
    from utility_parser import SENDERS, parse_message


def pdf_text(data):
    # Poppler gets only a bounded PDF attachment via stdin, no URLs or shell.
    p=subprocess.run(["/usr/bin/pdftotext","-layout","-","-"],input=data,
                     stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=30,check=True)
    if len(p.stdout)>1_000_000:raise ValueError("pdf_text_too_large")
    return p.stdout.decode("utf-8")


def salt_file(path):
    path=Path(path)
    try:
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    except FileExistsError:pass
    else:
        with os.fdopen(fd,"wb") as f:f.write(os.urandom(32));f.flush();os.fsync(f.fileno())
    b=path.read_bytes()
    if len(b)!=32:raise RuntimeError("invalid private utility identity salt")
    return b


def candidates(c,*filters):
    senders=list(SENDERS)
    query=[]
    for sender in senders[:-1]:query.extend(("OR","FROM",sender))
    query.extend(("FROM",senders[-1]))
    typ,rows=c.uid("SEARCH",None,*filters,*query)
    if typ!="OK":raise RuntimeError("utility mail search failed")
    return {int(i) for i in rows[0].split() if i.isdigit()}


def read_uid(reader,c,uid,salt,archive):
    raw=reader.fetch_bytes(c,uid,"(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
    if raw is None:raise RuntimeError("header unavailable")
    header=reader.BytesParser(policy=reader.policy.default).parsebytes(raw)
    sender=reader.parseaddr(str(header.get("From","")))[1].casefold()
    source=SENDERS.get(sender)
    if not source:return None
    subject=str(header.get("Subject","")).casefold()
    # Ignore marketing, payments already collected by fiscal receipt workflow, password mail and unrelated notifications.
    if not ((source=="astrc" and subject.startswith("квитанция за")) or
            (source=="rostelecom" and subject.startswith(("счёт от пао «ростелеком»","счет от пао «ростелеком»"))) or
            (source=="my_gas" and subject=="информация о передаче показаний") or
            (source=="gas_invoice_link" and "платежный документ на оплату газа" in subject)):
        return None
    if source=="gas_invoice_link":
        # No body/short URL required to report lack of accessible invoice.
        return parse_message(header,salt,pdf_text)
    typ,info=c.uid("FETCH",str(uid),"(RFC822.SIZE)")
    size=re.search(rb"RFC822\.SIZE\s+(\d+)",b" ".join(v for v in info or [] if isinstance(v,bytes))) if typ=="OK" else None
    if not size:raise RuntimeError("message size unavailable")
    if int(size[1])>6_000_000:return {"source":source,"status":"review","reason":"message_too_large"}
    raw=reader.fetch_bytes(c,uid,"(BODY.PEEK[])")
    if raw is None:raise RuntimeError("body unavailable")
    if len(raw)>6_000_000:return {"source":source,"status":"review","reason":"message_too_large"}
    msg=reader.BytesParser(policy=reader.policy.default).parsebytes(raw)
    if reader.parseaddr(str(msg.get("From","")))[1].casefold()!=sender:
        return {"source":source,"status":"review","reason":"sender_mismatch"}
    sha=None
    def extract(data):
        nonlocal sha
        sha=archive(data)
        return pdf_text(data)
    try:
        record=parse_message(msg,salt,extract)
    except (ValueError,TypeError,IndexError,KeyError,ArithmeticError,UnicodeError,subprocess.CalledProcessError):
        record={"source":source,"status":"review","reason":"unsupported_document"}
    if record is not None and sha:record["document_sha256"]=sha
    return record
    # A missing converter or timeout is an infrastructure failure: retain UID for retry.


def archive_pdf(spool,data):
    if not isinstance(data,bytes) or not data.startswith(b"%PDF-") or len(data)>4_000_000:raise ValueError("invalid_pdf")
    digest=hashlib.sha256(data).hexdigest()
    directory=Path(spool)/"documents";directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    target=directory/(digest+".pdf")
    if target.exists():
        if target.is_symlink() or target.stat().st_size>4_000_000 or hashlib.sha256(target.read_bytes()).hexdigest()!=digest:raise RuntimeError("archive file mismatch")
        return digest
    with tempfile.NamedTemporaryFile(dir=directory,delete=False) as f:
        name=f.name
        try:f.write(data);f.flush();os.fsync(f.fileno())
        except BaseException:os.unlink(name);raise
    os.replace(name,target)
    fd=os.open(directory,os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)
    return digest


def poll(reader,source,state,spool,salt_path,start_date,batch=40):
    state=Path(state);spool=Path(spool);salt_path=Path(salt_path)
    state.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    spool.mkdir(mode=0o700,parents=True,exist_ok=True)
    salt=salt_file(salt_path)
    with state.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        old=json.loads(state.read_text()) if state.exists() else None
        if old and old.get("mail_source")!=source:raise RuntimeError("wrong mailbox cursor")
        start=(old or {}).get("start_date") or start_date
        with reader.mailbox(source) as c:
            validity=mailbox_response(c,"UIDVALIDITY");next_uid=mailbox_response(c,"UIDNEXT")
            last=old["last_uid"] if old and old["uidvalidity"]==validity else 0
            query=("UID",f"{last+1}:*") if last else ("SINCE",reader.imap_date(dt.date.fromisoformat(start)))
            uids=sorted(uid for uid in candidates(c,*query) if last<uid<next_uid)
            count=0
            def save(uid):atomic_json(state,{"mail_source":source,"uidvalidity":validity,"last_uid":uid,"start_date":start})
            for uid in uids[:batch]:
                record=read_uid(reader,c,uid,salt,lambda data:archive_pdf(spool,data))
                if record is not None:
                    atomic_json(spool/f"utility-{source}-{validity}-{uid}.json",record);count+=1
                save(uid)
            if len(uids)<=batch:save(max(last,next_uid-1))
            return {"checked":min(batch,len(uids)),"queued":count,"remaining":max(0,len(uids)-batch)}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--reader",required=True,type=Path);p.add_argument("--source",choices=("gmail","yandex"),required=True)
    for k in ("state","spool","salt"):p.add_argument("--"+k,required=True,type=Path)
    p.add_argument("--start-date",required=True);p.add_argument("--batch",type=int,default=40)
    a=p.parse_args();dt.date.fromisoformat(a.start_date)
    if not 1<=a.batch<=100:p.error("batch 1..100")
    os.umask(0o077)
    a.reader=a.reader.resolve();a.state=a.state.resolve();a.spool=a.spool.resolve();a.salt=a.salt.resolve()
    os.chdir(a.reader.parent)
    spec=importlib.util.spec_from_file_location("private_receipt_reader",a.reader)
    reader=importlib.util.module_from_spec(spec);spec.loader.exec_module(reader)
    print(json.dumps(poll(reader,a.source,a.state,a.spool,a.salt,a.start_date,a.batch)))


if __name__=="__main__":main()
