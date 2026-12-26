"""Export a consistent, minimal read-only analytics snapshot from the bot DB."""
from __future__ import annotations

import argparse
import datetime as dt
import grp
import json
import os
import re
import sqlite3
import tempfile
from pathlib import Path


# No account numbers, bank comments, fiscal identifiers, mail or credentials
# in the analytics snapshot. Only the fields used by the fixed read tools.
TABLES = {
    "categories": (("id","INTEGER"),("name","TEXT"),("is_active","INTEGER")),
    "transactions": (("id","INTEGER"),("type","TEXT"),("amount","REAL"),("category_id","INTEGER"),("operation_date","TEXT"),("import_id","INTEGER"),("merchant_hint","TEXT")),
    "statement_imports": (("id","INTEGER"),("statement_type","TEXT")),
    "receipt_records": (("id","INTEGER"),("store","TEXT"),("receipt_date","TEXT"),("receipt_time","TEXT"),("total_kopecks","INTEGER"),("receipt_type","TEXT"),("payload","TEXT"),("status","TEXT"),("transaction_id","INTEGER")),
    "budget_limits": (("id","INTEGER"),("category_id","INTEGER"),("monthly_limit","REAL"),("is_active","INTEGER")),
    "regular_payments": (("id","INTEGER"),("title","TEXT"),("day_of_month","INTEGER"),("amount","REAL"),("category_id","INTEGER"),("is_active","INTEGER"),("last_paid_at","TEXT")),
    "snapshot_meta": (("key","TEXT"),("value","TEXT")),
}

METER_FIELDS=("id","utility","reading_date","value","unit")
METER_OPTIONAL=("meter_key","provider","account_key","previous_value","consumption","method","source")
BILL_FIELDS=(("id","INTEGER"),("utility","TEXT"),("provider","TEXT"),("account_key","TEXT"),
    ("period","TEXT"),("received_date","TEXT"),("document_date","TEXT"),("due_date","TEXT"),
    ("opening_debt_kopecks","INTEGER"),("charged_kopecks","INTEGER"),("paid_kopecks","INTEGER"),
    ("closing_debt_kopecks","INTEGER"),("due_kopecks","INTEGER"),("penalty_kopecks","INTEGER"),
    ("last_payment_date","TEXT"),("last_payment_kopecks","INTEGER"),("volume","TEXT"),
    ("volume_unit","TEXT"),("volume_basis","TEXT"),("tariff","TEXT"),("source","TEXT"))


def readonly(path):
    c=sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=10)
    c.row_factory=sqlite3.Row
    c.execute("PRAGMA query_only=ON")
    return c


def redact(s):
    # Keep product model/brand/pack sizes; redact explicit personal identifiers.
    s=str(s or "")
    s=re.sub(r"(?:\bЛС\b|лицевой\s+сч[её]т|сч[её]т\s+№|телефон)\s*[:№]?\s*[\d\s-]{6,}", "[скрыто]",s,flags=re.I)
    s=re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-zА-Яа-я]{2,}", "[email]",s)
    return s


def merchant_hint(comment):
    # Public brand names only; bank descriptions are not exposed to MCP.
    n=re.sub(r"[^a-zа-я0-9]","",str(comment or "").casefold().replace("ё","е"))
    for name,aliases in (
        ("Ozon",("ozon","озон")),("Wildberries",("wildberries","вайлдберриз")),
        ("Пятёрочка",("пятерочка","pyaterochka","агроторг","5ka")),
        ("Магнит",("magnit","магнит","тандер")),("Лента",("лента","lenta")),
        ("Перекрёсток",("перекресток","perekrestok")),("О’КЕЙ",("окей","okey","okay")),
        ("Яндекс Еда",("yandexeda","яндекседа","yandexfood","yandexeats")),
        ("Яндекс 360",("yandex360","яндекс360")),("Яндекс Плюс",("yandexplus","яндексплюс")),
        ("Ростелеком",("rostelecom","ростелеком")),("Газпром межрегионгаз",("межрегионгаз",)),
        ("Астраханская энергосбытовая компания",("астраханскаяэнергосбытовая","астсбыт","astsbyt","энергосбыт","электроснабж")),
        ("ЭкоЦентр",("экоцентр","ecocenter")),
    ):
        if any(a in n for a in aliases):return name
    if re.search(r"(?:yandex|яндекс)\d{0,8}360",n):return "Яндекс 360"
    return None


def clean_payload(raw):
    try:
        p=json.loads(raw)
        if not isinstance(p,dict):return '{"invalid_payload":true}'
    except (ValueError,TypeError):
        return '{"invalid_payload":true}'
    # Retain exact printed values and linkage metadata, not raw email or fiscal IDs.
    out={k:p[k] for k in ("receipt_date_local","receipt_time_local","total","items_sum",
                           "payment_confirmed","payment_basis","payment_method","mail_source",
                           "settlement_of_receipt_id","unallocated_difference_kopecks","adjustment_reason") if k in p}
    if not isinstance(p.get("items"),list):
        out["invalid_payload"]=True;return json.dumps(out,ensure_ascii=False)
    items=[]
    for i,x in enumerate(p["items"],1):
        if not isinstance(x,dict):out["invalid_payload"]=True;continue
        row={k:x.get(k) for k in ("quantity","unit","unit_price","line_total")}
        row["name"]=redact(x.get("name"));row["line_number"]=i
        items.append(row)
    out["items"]=items
    return json.dumps(out,ensure_ascii=False,separators=(",",":"))


def create_table(dst,name,fields):
    dst.execute("CREATE TABLE "+name+" ("+",".join(k+" "+typ for k,typ in fields)+")")


def insert_rows(dst,name,fields,rows):
    dst.executemany("INSERT INTO "+name+" VALUES ("+",".join("?" for _ in fields)+")",rows)


def export_snapshot(source,output,group=None):
    source=Path(source).resolve();output=Path(output).resolve()
    if source==output:raise ValueError("source and output must be different")
    if not output.parent.is_dir():raise ValueError("snapshot directory must already exist")
    fd,temp=tempfile.mkstemp(prefix=".finance-",suffix=".db",dir=output.parent);os.close(fd)
    src=readonly(source)
    dst=sqlite3.connect(temp)
    try:
        src.execute("BEGIN")   # one SQLite read snapshot, including concurrent WAL commits
        present={x[0] for x in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for name,fields in TABLES.items():
            create_table(dst,name,fields)
            if name=="snapshot_meta":continue
            if name not in present:
                if name in {"budget_limits","regular_payments","statement_imports"}:continue
                raise RuntimeError("required finance table missing: "+name)
            if name=="transactions":
                rows=((r["id"],r["type"],r["amount"],r["category_id"],r["operation_date"],r["import_id"],merchant_hint(r["comment"])) for r in src.execute("SELECT id,type,amount,category_id,operation_date,import_id,comment FROM transactions"))
            elif name=="receipt_records":
                rows=((r["id"],r["store"],r["receipt_date"],r["receipt_time"],r["total_kopecks"],r["receipt_type"],clean_payload(r["payload"]),r["status"],r["transaction_id"]) for r in src.execute("SELECT id,store,receipt_date,receipt_time,total_kopecks,receipt_type,payload,status,transaction_id FROM receipt_records"))
            elif name=="regular_payments":
                rows=((r["id"],redact(r["title"]),r["day_of_month"],r["amount"],r["category_id"],r["is_active"],r["last_paid_at"]) for r in src.execute("SELECT id,title,day_of_month,amount,category_id,is_active,last_paid_at FROM regular_payments"))
            else:
                rows=src.execute("SELECT "+",".join(k for k,_ in fields)+" FROM "+name)
            insert_rows(dst,name,fields,rows)
        meters="not_recorded"
        if "meter_readings" in present:
            fields={r[1] for r in src.execute("PRAGMA table_info(meter_readings)")}
            if set(METER_FIELDS)<=fields:
                schema=(("id","INTEGER"),("utility","TEXT"),("reading_date","TEXT"),("value","TEXT"),("unit","TEXT"))+tuple((k,"TEXT") for k in METER_OPTIONAL)
                create_table(dst,"meter_readings",schema)
                keys=[k if k in fields else "NULL AS "+k for k in METER_OPTIONAL]
                values=((r["id"],r["utility"],r["reading_date"],r["value"],r["unit"],*(redact(r[k]) if r[k] is not None else None for k in METER_OPTIONAL))
                        for r in src.execute("SELECT id,utility,reading_date,CAST(value AS TEXT) AS value,unit,"+",".join(keys)+" FROM meter_readings"))
                insert_rows(dst,"meter_readings",schema,values)
                meters="available"
            else:
                meters="unsupported_schema"
        bills_status="not_recorded"
        if "utility_bills" in present:
            fields={r[1] for r in src.execute("PRAGMA table_info(utility_bills)")}
            if {k for k,_ in BILL_FIELDS}<=fields:
                schema=BILL_FIELDS+(("archived_pdf_count","INTEGER"),)
                create_table(dst,"utility_bills",schema)
                names=",".join("b."+k for k,_ in BILL_FIELDS)
                # Only a count of archived originals is exported, never PDFs, hashes, mail IDs or filenames.
                doc_count="(SELECT COUNT(*) FROM utility_bill_documents d WHERE d.bill_id=b.id)" if "utility_bill_documents" in present else "NULL"
                insert_rows(dst,"utility_bills",schema,src.execute("SELECT "+names+","+doc_count+" FROM utility_bills b"))
                bills_status="available"
            else:bills_status="unsupported_schema"
        if "utility_events" in present:
            fields={r[1] for r in src.execute("PRAGMA table_info(utility_events)")}
            if {"source","status"}<=fields:
                schema=(("source","TEXT"),("status","TEXT"),("count","INTEGER"))
                create_table(dst,"utility_import_summary",schema)
                insert_rows(dst,"utility_import_summary",schema,src.execute("SELECT source,status,COUNT(*) FROM utility_events GROUP BY source,status"))
        schema_version=src.execute("SELECT value FROM app_meta WHERE key='schema_version'").fetchone() if "app_meta" in present else None
        dst.executemany("INSERT INTO snapshot_meta VALUES (?,?)",[
            ("generated_at_utc",dt.datetime.now(dt.timezone.utc).isoformat()),
            ("source_schema_version",str(schema_version[0]) if schema_version else "unknown"),
            ("meter_readings_status",meters),
            ("utility_bills_status",bills_status),
        ])
        dst.execute("CREATE INDEX tx_date ON transactions(operation_date)")
        dst.execute("CREATE INDEX receipt_tx ON receipt_records(transaction_id)")
        dst.commit()
        assert dst.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
        dst.close();src.close()
        os.chmod(temp,0o640 if group is not None else 0o600)
        if group is not None:os.chown(temp,-1,grp.getgrnam(group).gr_gid)
        with open(temp,"rb") as f:os.fsync(f.fileno())
        os.replace(temp,output)
        fd=os.open(output.parent,os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
    finally:
        try:dst.close()
        except sqlite3.Error:pass
        try:src.close()
        except sqlite3.Error:pass
        if os.path.exists(temp):os.unlink(temp)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source",required=True)
    parser.add_argument("--output",required=True)
    parser.add_argument("--group",help="Optional dedicated reader OS group")
    args=parser.parse_args()
    export_snapshot(args.source,args.output,args.group)
    print("Analytics snapshot updated.")
