"""Idempotently record provider bills/meters without creating ledger transactions."""
from __future__ import annotations

import argparse
from collections import Counter
import datetime as dt
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from bot.database import get_connection
from bot.receipt_importer import load_spool

SOURCES={"astrc","rostelecom","my_gas","gas_invoice_link"}
UTILITIES={"Газ","Электроэнергия","Вода","ТКО","Интернет и ТВ"}
METHODS={"submitted","control","installation","management"}
BASES={"norm","meter","average","building_meter","annual_norm"}
PROVIDERS={"Астраханская энергосбытовая компания","ЭкоЦентр","Ростелеком","Газпром межрегионгаз Астрахань"}
BILL_FIELDS=("utility","provider","account_key","period","received_date","document_date","due_date",
             "opening_debt_kopecks","charged_kopecks","paid_kopecks","closing_debt_kopecks",
             "due_kopecks","penalty_kopecks","last_payment_date","last_payment_kopecks",
             "volume","volume_unit","volume_basis","tariff","source")
METER_FIELDS=("utility","provider","account_key","meter_key","reading_date","value","unit",
              "previous_value","consumption","method","source")


def migrate_utilities(c):
    c.execute("""CREATE TABLE IF NOT EXISTS utility_bills (
       id INTEGER PRIMARY KEY, utility TEXT NOT NULL, provider TEXT NOT NULL,
       account_key TEXT NOT NULL, period TEXT NOT NULL, received_date TEXT NOT NULL,
       document_date TEXT,due_date TEXT,opening_debt_kopecks INTEGER,charged_kopecks INTEGER NOT NULL,
       paid_kopecks INTEGER,closing_debt_kopecks INTEGER,due_kopecks INTEGER NOT NULL,
       penalty_kopecks INTEGER,last_payment_date TEXT,last_payment_kopecks INTEGER,
       volume TEXT,volume_unit TEXT,volume_basis TEXT,tariff TEXT,source TEXT NOT NULL,
       fingerprint TEXT NOT NULL UNIQUE,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS meter_readings (
       id INTEGER PRIMARY KEY, utility TEXT NOT NULL, provider TEXT NOT NULL,
       account_key TEXT NOT NULL,meter_key TEXT NOT NULL,reading_date TEXT NOT NULL,
       value TEXT NOT NULL,unit TEXT NOT NULL,previous_value TEXT,consumption TEXT,
       method TEXT NOT NULL,source TEXT NOT NULL,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
       UNIQUE(meter_key,reading_date,value)
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS utility_events (
       event_key TEXT PRIMARY KEY,source TEXT NOT NULL,status TEXT NOT NULL,note TEXT NOT NULL,
       notified_at TEXT,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS utility_documents (
       id INTEGER PRIMARY KEY, sha256 TEXT NOT NULL UNIQUE,
       mime_type TEXT NOT NULL CHECK(mime_type='application/pdf'),
       byte_count INTEGER NOT NULL CHECK(byte_count BETWEEN 1 AND 4000000),
       pdf BLOB NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS utility_document_events (
       event_key TEXT NOT NULL,document_id INTEGER NOT NULL,
       PRIMARY KEY(event_key,document_id),
       FOREIGN KEY(event_key) REFERENCES utility_events(event_key),
       FOREIGN KEY(document_id) REFERENCES utility_documents(id)
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS utility_bill_documents (
       bill_id INTEGER NOT NULL,document_id INTEGER NOT NULL,
       PRIMARY KEY(bill_id,document_id),
       FOREIGN KEY(bill_id) REFERENCES utility_bills(id),
       FOREIGN KEY(document_id) REFERENCES utility_documents(id)
    )""")
    c.execute("CREATE INDEX IF NOT EXISTS utility_bill_period_idx ON utility_bills(provider,account_key,period)")
    c.execute("CREATE INDEX IF NOT EXISTS meter_reading_date_idx ON meter_readings(meter_key,reading_date)")


def day(s):
    if not isinstance(s,str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",s):raise ValueError("invalid_date")
    return dt.date.fromisoformat(s)


def ident(s):
    return isinstance(s,str) and re.fullmatch(r"[a-f0-9]{64}",s) is not None


def decimal_value(s):
    if not isinstance(s,str) or not re.fullmatch(r"\d{1,12}(?:\.\d{1,8})?",s):raise ValueError("invalid_decimal")
    return Decimal(s)


def validate_common(r):
    if not isinstance(r,dict) or r.get("utility") not in UTILITIES or r.get("provider") not in PROVIDERS:
        raise ValueError("invalid_service")
    if not ident(r.get("account_key")) or r.get("source") not in SOURCES:raise ValueError("invalid_identity")
    expected={"astrc":{"Электроэнергия":"Астраханская энергосбытовая компания","ТКО":"ЭкоЦентр"},
              "rostelecom":{"Интернет и ТВ":"Ростелеком"},"my_gas":{"Газ":"Газпром межрегионгаз Астрахань"}}
    if expected.get(r["source"],{}).get(r["utility"])!=r["provider"]:raise ValueError("source_provider_mismatch")


def validate_bill(r):
    validate_common(r)
    if r["source"] not in {"astrc","rostelecom"}:raise ValueError("wrong_bill_source")
    if not isinstance(r.get("period"),str) or not re.fullmatch(r"\d{4}-\d{2}",r["period"]):raise ValueError("invalid_period")
    day(r["period"]+"-01");day(r["received_date"])
    for k in ("document_date","due_date","last_payment_date"):
        if r.get(k) is not None:day(r[k])
    for k in (x for x in BILL_FIELDS if x.endswith("_kopecks")):
        v=r.get(k)
        if v is not None and (type(v) is not int or abs(v)>10**12):raise ValueError("invalid_money")
        if k in {"due_kopecks","penalty_kopecks","paid_kopecks","last_payment_kopecks"} and v is not None and v<0:raise ValueError("negative_payment")
    if r.get("due_kopecks") is None or r.get("charged_kopecks") is None:raise ValueError("missing_amount")
    if (r.get("last_payment_date") is None)!=(r.get("last_payment_kopecks") is None):raise ValueError("partial_payment")
    if r.get("volume") is not None:
        decimal_value(r["volume"]);decimal_value(r["tariff"])
        if r.get("volume_basis") not in BASES or r.get("volume_unit") not in {"кВт·ч","м³"}:raise ValueError("invalid_consumption")
    elif any(r.get(k) is not None for k in ("volume_basis","volume_unit","tariff")):raise ValueError("partial_consumption")
    if r["source"]=="rostelecom":
        if any(r.get(k) is None for k in ("opening_debt_kopecks","closing_debt_kopecks","paid_kopecks")):raise ValueError("missing_balance")
        if r["opening_debt_kopecks"]+r["charged_kopecks"]-r["paid_kopecks"]!=r["closing_debt_kopecks"] or r["due_kopecks"]!=max(0,r["closing_debt_kopecks"]):raise ValueError("balance_mismatch")
    return {k:r.get(k) for k in BILL_FIELDS}


def validate_reading(r):
    validate_common(r)
    if r["source"] not in {"astrc","my_gas"} or not ident(r.get("meter_key")):raise ValueError("invalid_meter")
    if r["utility"] not in {"Газ","Электроэнергия","Вода"} or r["unit"]!=("кВт·ч" if r["utility"]=="Электроэнергия" else "м³") or r["method"] not in METHODS:raise ValueError("invalid_reading_type")
    day(r["reading_date"]);v=decimal_value(r["value"])
    if (r.get("previous_value") is None)!=(r.get("consumption") is None):raise ValueError("partial_delta")
    if r.get("previous_value") is not None and v-decimal_value(r["previous_value"])!=decimal_value(r["consumption"]):raise ValueError("delta_mismatch")
    return {k:r.get(k) for k in METER_FIELDS}


def insert_bill(c,b):
    # Exclude delivery date: identical provider statements resent through another mailbox are not new bills.
    fingerprint=hashlib.sha256(json.dumps({k:v for k,v in b.items() if k!="received_date"},ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    cols=BILL_FIELDS+("fingerprint",)
    inserted=c.execute("INSERT OR IGNORE INTO utility_bills("+",".join(cols)+") VALUES ("+",".join("?" for _ in cols)+")",(*[b[k] for k in BILL_FIELDS],fingerprint)).rowcount
    bill_id=c.execute("SELECT id FROM utility_bills WHERE fingerprint=?",(fingerprint,)).fetchone()[0]
    return bill_id,inserted


def insert_reading(c,r):
    return c.execute("INSERT OR IGNORE INTO meter_readings("+",".join(METER_FIELDS)+") VALUES ("+",".join("?" for _ in METER_FIELDS)+")",tuple(r[k] for k in METER_FIELDS)).rowcount


def load_document(directory,digest):
    if not ident(digest):raise ValueError("invalid_document_hash")
    p=Path(directory)/"documents"/(digest+".pdf")
    if p.is_symlink():raise ValueError("unsafe_document_path")
    if not p.is_file():raise FileNotFoundError("document_pending")
    if p.stat().st_size>4_000_000:raise ValueError("document_too_large")
    return p.read_bytes()


def insert_document(c,digest,data):
    if not ident(digest) or not isinstance(data,bytes) or not 1<=len(data)<=4_000_000 or not data.startswith(b"%PDF-") or hashlib.sha256(data).hexdigest()!=digest:
        raise ValueError("invalid_document")
    inserted=c.execute("INSERT OR IGNORE INTO utility_documents(sha256,mime_type,byte_count,pdf) VALUES (?,'application/pdf',?,?)",(digest,len(data),data)).rowcount
    ident_id=c.execute("SELECT id FROM utility_documents WHERE sha256=?",(digest,)).fetchone()[0]
    return ident_id,inserted


def import_batch(c,records,*,document_loader=None):
    migrate_utilities(c)
    result=Counter()
    for event,r in records:
        if c.execute("SELECT 1 FROM utility_events WHERE event_key=?",(event,)).fetchone():continue
        source=r.get("source") if isinstance(r,dict) else None
        if source not in SOURCES:source="unknown"
        status="review";note="Документ ЖКУ требует проверки";document_id=None
        digest=r.get("document_sha256") if isinstance(r,dict) else None
        if digest is not None and source not in {"astrc","rostelecom"}:
            r={"source":source,"status":"review"};note="PDF от неподдерживаемого источника"
            digest=None
        if digest is not None:
            try:
                if document_loader is None:raise FileNotFoundError("document_pending")
                document_id,inserted=insert_document(c,digest,document_loader(digest))
                result["documents"]+=inserted
            except FileNotFoundError:
                result["document_pending"]+=1;continue
            except (ValueError,TypeError):
                r={"source":source,"status":"review"};note="PDF не прошёл контроль целостности"
        if isinstance(r,dict) and r.get("status")=="link_only" and source=="gas_invoice_link":
            status="link_only";note="Газ: выставлен документ, доступен только по ссылке; сумма не учтена"
        elif isinstance(r,dict) and r.get("status")=="complete" and source!="unknown":
            try:
                raw_bills=r.get("bills");raw_readings=r.get("readings")
                if not isinstance(raw_bills,list) or not isinstance(raw_readings,list) or not 1<=len(raw_bills)+len(raw_readings)<=20:raise ValueError("invalid_document")
                bills=[validate_bill(b) for b in raw_bills];meters=[validate_reading(m) for m in raw_readings]
                if any(x["source"]!=source for x in bills+meters):raise ValueError("source_mismatch")
                # All rows validate before any insert, so a partially malformed bill is never recorded.
                nb=0
                for b in bills:
                    bill_id,inserted=insert_bill(c,b);nb+=inserted
                    if document_id is not None:c.execute("INSERT OR IGNORE INTO utility_bill_documents VALUES (?,?)",(bill_id,document_id))
                nm=sum(insert_reading(c,m) for m in meters)
                status="recorded" if nb or nm else "duplicate"
                note=f"ЖКУ, {next(iter(bills or meters))['provider']}: новых счетов {nb}, показаний {nm}"
                result["bills"]+=nb;result["readings"]+=nm
            except (ValueError,TypeError,KeyError,ArithmeticError):pass
        c.execute("INSERT INTO utility_events(event_key,source,status,note,notified_at) VALUES (?,?,?,?,CASE WHEN ?='duplicate' THEN CURRENT_TIMESTAMP ELSE NULL END)",
                  (event,source,status,note,status));result[status]+=1
        if document_id is not None:c.execute("INSERT OR IGNORE INTO utility_document_events VALUES (?,?)",(event,document_id))
    return dict(result)


def import_spool(directory,*,db_path=None,dry_run=False):
    c=sqlite3.connect(Path(db_path).resolve().as_uri()+"?mode=rw",uri=True) if db_path else get_connection()
    c.row_factory=sqlite3.Row
    try:
        c.execute("BEGIN IMMEDIATE");migrate_utilities(c)
        known={r[0] for r in c.execute("SELECT event_key FROM utility_events")}
        result=import_batch(c,load_spool(directory,known),document_loader=lambda digest:load_document(directory,digest))
        if dry_run:c.rollback()
        else:c.commit()
        return result
    except BaseException:c.rollback();raise
    finally:c.close()


def pending_notifications(limit=100):
    c=get_connection()
    try:
        return [dict(r) for r in c.execute("SELECT event_key,source,status,note FROM utility_events WHERE notified_at IS NULL ORDER BY created_at,event_key LIMIT ?",(limit,))]
    finally:c.close()


def notification_summary(events):
    # Both gas senders describe different events of the same service.
    labels={"gas_invoice_link":"Газ (Газпром межрегионгаз Астрахань)",
            "my_gas":"Газ (Газпром межрегионгаз Астрахань)",
            "astrc":"Астраханская энергосбытовая компания",
            "rostelecom":"Ростелеком"}
    groups={}
    for event in events:
        label=labels.get(event["source"],"Прочие ЖКУ")
        counts=groups.setdefault(label,Counter())
        status=event["status"]
        if status=="recorded":
            match=re.fullmatch(r"ЖКУ, .+: новых счетов (\d+), показаний (\d+)",event["note"])
            if match:
                counts["bills"]+=int(match[1])
                counts["readings"]+=int(match[2])
            else:
                counts["recorded"]+=1
        else:
            counts[status]+=1
    lines=["🏠 ЖКУ (счета и показания, не оплаты)"]
    for label,counts in groups.items():
        details=[]
        for key,title in (("bills","новых счетов"),("readings","показаний"),("recorded","обработано документов"),
                          ("link_only","писем со ссылками на счета"),("review","требуют проверки")):
            if counts[key]:
                detail=f"{title}: {counts[key]}"
                if key=="link_only":
                    detail+=" (суммы неизвестны)"
                details.append(detail)
        if details:
            icon="⚠️" if counts["link_only"] or counts["review"] else "✅"
            lines.append(f"{icon} {label}: "+"; ".join(details))
    return "\n".join(lines)


def notified(keys):
    c=get_connection()
    try:
        with c:c.executemany("UPDATE utility_events SET notified_at=CURRENT_TIMESTAMP WHERE event_key=?",[(k,) for k in keys])
    finally:c.close()



def list_documents(period=None,limit=12):
    if period is not None:
        if not isinstance(period,str) or not re.fullmatch(r"\d{4}-\d{2}",period):raise ValueError("use YYYY-MM")
        day(period+"-01")
    if not 1<=limit<=30:raise ValueError("invalid limit")
    c=get_connection()
    try:
        # A combined bill can have many utility rows; one original PDF per button.
        sql="""SELECT d.id,d.byte_count,MIN(b.period) AS period,
            GROUP_CONCAT(DISTINCT b.utility) AS utilities,
            GROUP_CONCAT(DISTINCT e.source) AS sources
            FROM utility_documents d
            LEFT JOIN utility_bill_documents l ON l.document_id=d.id
            LEFT JOIN utility_bills b ON b.id=l.bill_id
            LEFT JOIN utility_document_events de ON de.document_id=d.id
            LEFT JOIN utility_events e ON e.event_key=de.event_key"""
        params=[]
        if period is not None:sql+=" WHERE b.period=?";params.append(period)
        sql+=" GROUP BY d.id ORDER BY period DESC,d.id DESC LIMIT ?";params.append(limit)
        return [dict(r) for r in c.execute(sql,params)]
    finally:c.close()


def get_document(document_id):
    if type(document_id) is not int or not 1<=document_id<=2**63-1:raise ValueError("invalid_document_id")
    c=get_connection()
    try:
        row=c.execute("""SELECT d.pdf,d.sha256,d.byte_count,MIN(b.period) AS period
                       FROM utility_documents d LEFT JOIN utility_bill_documents l ON l.document_id=d.id
                       LEFT JOIN utility_bills b ON b.id=l.bill_id WHERE d.id=? GROUP BY d.id""",(document_id,)).fetchone()
        if row is None:return None
        data=row["pdf"]
        if len(data)!=row["byte_count"] or not data.startswith(b"%PDF-") or hashlib.sha256(data).hexdigest()!=row["sha256"]:raise ValueError("archive_integrity_failure")
        return {"pdf":data,"filename":f"utility-bill-{row['period'] or 'review'}-{document_id}.pdf"}
    finally:c.close()


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--db",required=True);p.add_argument("--spool",required=True);p.add_argument("--apply",action="store_true")
    a=p.parse_args();print(json.dumps(import_spool(a.spool,db_path=a.db,dry_run=not a.apply),ensure_ascii=False))
