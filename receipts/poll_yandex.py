"""Private host-side IMAP poller for Yandex or Gmail. Reuses the installed read-only MCP parser."""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import importlib.util
import json
import os
import re
import tempfile
from decimal import Decimal
from pathlib import Path


def atomic_json(path, value):
    with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=path.parent,delete=False) as out:
        try:
            json.dump(value,out,ensure_ascii=False,separators=(",",":"))
            out.flush();os.fsync(out.fileno())
            name=out.name
        except BaseException:
            os.unlink(out.name);raise
    os.replace(name,path)
    # Durable write of the queue entry before advance of the UID cursor.
    fd=os.open(path.parent,os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)


def payment_confirmed(record, lines):
    # The existing service parsers require cashless amount == total. For retail,
    # verify actual current tender separately; fiscal total can be advance offset.
    if record.get("source") in {"yandex_ofd","first_ofd","saby","odata"}:
        return True
    paid={}
    pattern=re.compile(r"^(безналичными|наличными|безналичные|наличные|электронными|безналичная оплата|наличная оплата|оплата безналичными|оплата наличными)\s*[:.]?\s*(.*)$",re.I)
    def money(s):
        s=str(s).replace("₽","").replace(" ","").replace("\xa0","").replace(",",".").strip()
        return Decimal(s) if re.fullmatch(r"\d+\.\d{2}",s) else None
    for i,raw in enumerate(lines):
        line=" ".join(raw.split())
        match=pattern.fullmatch(line)
        if match:
            name=match[1]
            value=money(match[2]) if match[2] else money(lines[i+1]) if i+1<len(lines) else None
        else:
            suffix=re.fullmatch(r"([\d., ]+\s*₽?)\s+(безналичными|наличными|электронными)",line,re.I)
            if not suffix:continue
            value=money(suffix[1]);name=suffix[2]
        if value is None:continue
        label="cashless" if "безналич" in name.casefold() or "электронными" in name.casefold() else "cash"
        if label in paid and paid[label]!=value:return False
        paid[label]=value
    return bool(paid) and sum(paid.values())==Decimal(record["total"])>0


def read_uid(reader,c,uid):
    raw=reader.fetch_bytes(c,uid,"(BODY.PEEK[HEADER.FIELDS (FROM)])")
    if raw is None:raise RuntimeError("header unavailable; cursor unchanged")
    header=reader.BytesParser(policy=reader.policy.default).parsebytes(raw)
    sender=reader.parseaddr(str(header.get("From","")))[1].casefold()
    provider=reader.SOURCES.get(sender)
    if not provider:return None
    if provider in {"utility_bill","telecom_bill"}:
        return {"source":provider,"detail_status":"bill_not_payment"}
    status,size_data=c.uid("FETCH",str(uid),"(RFC822.SIZE)")
    size=re.search(rb"RFC822\.SIZE\s+(\d+)",b" ".join(v for v in size_data or [] if isinstance(v,bytes))) if status=="OK" else None
    if size is None:raise RuntimeError("size unavailable; cursor unchanged")
    if int(size[1])>reader.LIMIT_BYTES:return {"source":provider,"detail_status":"message_too_large"}
    raw=reader.fetch_bytes(c,uid,"(BODY.PEEK[])")
    if raw is None:raise RuntimeError("body unavailable; cursor unchanged")
    if len(raw)>reader.LIMIT_BYTES:return {"source":provider,"detail_status":"message_too_large"}
    mail=reader.BytesParser(policy=reader.policy.default).parsebytes(raw)
    if reader.parseaddr(str(mail.get("From","")))[1].casefold()!=sender:
        return {"source":provider,"detail_status":"sender_mismatch"}
    try:
        lines=reader.body_lines(mail)
        record=reader.receipt_status(lines,provider)
        if record.get("detail_status")=="complete":
            record["payment_confirmed"]=payment_confirmed(record,lines)
    except (ValueError,TypeError,KeyError,IndexError,ArithmeticError,UnicodeError):
        return {"source":provider,"detail_status":"parse_error"}
    # Do not place raw bodies, subject/address, links or credentials in queue.
    record.pop("seller",None)
    return record


def mailbox_response(c,name):
    _,values=c.response(name)
    if not values or not values[0] or not re.fullmatch(rb"\d+",values[0]):
        raise RuntimeError(f"missing {name}")
    return int(values[0])


def poll(reader, state_file, spool, start_date=None, batch=200, mail_source="yandex"):
    state_file=Path(state_file);spool=Path(spool)
    state_file.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    spool.mkdir(mode=0o700,parents=True,exist_ok=True)
    with (state_file.parent/".poll.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        state=json.loads(state_file.read_text()) if state_file.exists() else None
        if mail_source not in {"gmail","yandex"}:raise ValueError("unsupported mailbox")
        if state and state.get("mail_source","yandex")!=mail_source:
            raise RuntimeError("cursor belongs to another mailbox")
        with (reader.mailbox() if mail_source=="yandex" else reader.mailbox("gmail")) as c:
            validity=mailbox_response(c,"UIDVALIDITY")
            initial_uidnext=mailbox_response(c,"UIDNEXT")
            if not state or state["uidvalidity"]!=validity:
                # A mailbox UID reset invalidates a numeric cursor. Rescan from
                # the explicitly persisted starting date; fiscal keys deduplicate.
                start=(state or {}).get("start_date") or start_date or dt.date.today().isoformat()
                last=0
                query=("SINCE",reader.imap_date(dt.date.fromisoformat(start)))
            else:
                start=state["start_date"];last=state["last_uid"]
                query=("UID",f"{last+1}:*")
            if hasattr(reader,"candidate_uids"):
                matches=reader.candidate_uids(c,*query)
            else:
                status,data=c.uid("SEARCH",None,*query)
                if status!="OK":raise RuntimeError("IMAP search failed")
                matches={int(v) for v in data[0].split() if v.isdigit()}
            uids=sorted(uid for uid in matches if uid>last)
            # For an initial historical scan, persist its lower bound only after
            # processing a UID; subsequent UIDs are always new arrivals.
            checked=queued=0
            for uid in uids[:batch]:
                record=read_uid(reader,c,uid)
                if record is not None:
                    record["mail_source"]=mail_source
                    atomic_json(spool/f"{mail_source}-{validity}-{uid}.json",record);queued+=1
                last=uid;checked+=1
                atomic_json(state_file,{"mail_source":mail_source,"uidvalidity":validity,"last_uid":last,"start_date":start})
            # After a complete server-side allowlist search, skip non-candidates
            # only up to the UIDNEXT snapshot from SELECT. New arrivals remain eligible.
            if len(uids)<=batch:
                atomic_json(state_file,{"mail_source":mail_source,"uidvalidity":validity,"last_uid":max(last,initial_uidnext-1),"start_date":start})
            return {"checked":checked,"queued":queued,"remaining":max(0,len(uids)-batch)}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--reader",required=True,type=Path,help="installed trusted read-only parser server.py")
    parser.add_argument("--source",choices=("yandex","gmail"),default="yandex")
    parser.add_argument("--state",required=True,type=Path)
    parser.add_argument("--spool",required=True,type=Path)
    parser.add_argument("--start-date",help="inclusive first-run IMAP date; default today")
    parser.add_argument("--batch",type=int,default=200)
    args=parser.parse_args()
    if args.start_date:dt.date.fromisoformat(args.start_date)
    if not 1<=args.batch<=1000:parser.error("--batch must be 1..1000")
    os.umask(0o077)
    # FastMCP loads settings relative to its working directory. Do not depend
    # on the caller's possibly inaccessible home or untrusted .env file.
    args.reader=args.reader.resolve();args.state=args.state.resolve();args.spool=args.spool.resolve()
    os.chdir(args.reader.parent)
    spec=importlib.util.spec_from_file_location("private_receipt_reader",args.reader)
    reader=importlib.util.module_from_spec(spec);spec.loader.exec_module(reader)
    # The trusted parser obtains credentials from its own restricted environment.
    print(json.dumps(poll(reader,args.state,args.spool,args.start_date,args.batch,args.source)))


if __name__=="__main__":main()
