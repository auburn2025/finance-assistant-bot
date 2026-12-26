"""Transactional import of structured fiscal receipts from a private spool."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from bot.database import CREDIT_PAYMENT_TITLE, get_connection

# Match merchant, not merely category/amount. Unknown aliases are deliberately reviewed.
MERCHANTS = {
    "Пятёрочка": ("Продукты", ("пятерочка", "pyaterochka", "агроторг", "5ka")),
    "Перекрёсток": ("Продукты", ("перекресток", "perekrestok")),
    "Магнит": ("Продукты", ("магнит", "magnit", "тандер")),
    "Лента": ("Продукты", ("лента", "lenta")),
    "О’КЕЙ": ("Продукты", ("окей", "okey", "okay")),
    "Яндекс Еда": ("Кафе / фастфуд", ("яндекседа", "yandexeda", "yandexfood", "yandexeats")),
    "Яндекс Плюс": ("Цифровые сервисы", ("яндексплюс", "yandexplus")),
    "Ростелеком": ("Интернет", ("ростелеком", "rostelecom", "rt.ru")),
    "Газпром межрегионгаз": ("Газ отдельно", ("межрегионгаз", "mezhregiongaz")),
    "Электроэнергия": ("Электроэнергия", ("электроэнергия", "электроснабжение", "энергосбыт")),
    "Вода": ("Вода и водоотведение", ("водоснабжение", "водоотведение", "водоканал")),
    "Вывоз мусора": ("Вывоз мусора", ("обращениестко","вывозмусора")),
}
CAP = 2 * 1024 * 1024
EVENT_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")


def migrate_receipts(c):
    c.execute("""CREATE TABLE IF NOT EXISTS receipt_records (
      id INTEGER PRIMARY KEY, fn TEXT NOT NULL, fd TEXT NOT NULL, fpd TEXT NOT NULL,
      store TEXT NOT NULL, receipt_date TEXT NOT NULL, receipt_time TEXT NOT NULL,
      total_kopecks INTEGER NOT NULL, receipt_type TEXT NOT NULL,
      payload TEXT NOT NULL, status TEXT NOT NULL, transaction_id INTEGER,
      bank_import_id INTEGER, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      UNIQUE(fn,fd,fpd))""")
    c.execute("""CREATE TABLE IF NOT EXISTS receipt_events (
      event_key TEXT PRIMARY KEY, status TEXT NOT NULL, note TEXT NOT NULL,
      notified_at TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
    c.execute("""CREATE TABLE IF NOT EXISTS receipt_bank_reconciliations (
      import_id INTEGER NOT NULL, ordinal INTEGER NOT NULL, status TEXT NOT NULL,
      transaction_ids TEXT NOT NULL, detail TEXT NOT NULL,
      PRIMARY KEY(import_id,ordinal))""")
    c.execute("CREATE INDEX IF NOT EXISTS receipt_transaction_idx ON receipt_records(transaction_id)")
    for category in ("Кафе / фастфуд","Электроэнергия","Вода и водоотведение","Вывоз мусора"):
        c.execute("INSERT INTO categories(name) SELECT ? WHERE NOT EXISTS(SELECT 1 FROM categories WHERE name=?)",(category,category))


def kopecks(value, *, positive=False):
    # All source amounts are decimal strings, never binary floats.
    if not isinstance(value, str) or not re.fullmatch(r"\d{1,12}\.\d{2}", value):
        raise ValueError("invalid_money")
    n = int(Decimal(value)*100)
    if positive and not n:
        raise ValueError("zero_payment")
    return n


def normalized(value):
    return re.sub(r"[^a-zа-я0-9]", "", str(value).casefold().replace("ё","е"))


def merchant_config(store):
    if not isinstance(store,str):
        return None
    if store.startswith("Газпром межрегионгаз") and (store=="Газпром межрегионгаз" or store.startswith("Газпром межрегионгаз ")):
        return MERCHANTS["Газпром межрегионгаз"]
    # Only explicit utility merchants/service names, never a generic ЖКУ aggregator.
    if any(normalized(x) in normalized(store) for x in MERCHANTS["Электроэнергия"][1]):
        return MERCHANTS["Электроэнергия"]
    if any(normalized(x) in normalized(store) for x in MERCHANTS["Вода"][1]):
        return MERCHANTS["Вода"]
    return MERCHANTS.get(store)


def merchant_matches(store, text):
    config=merchant_config(store)
    return bool(config) and any(normalized(alias) in normalized(text) for alias in config[1])


def validate(r):
    if not isinstance(r,dict) or r.get("detail_status") != "complete":
        raise ValueError("unverified_receipt")
    store=r.get("store")
    if not merchant_config(store) or r.get("currency")!="RUB":
        raise ValueError("unknown_merchant_or_currency")
    date=dt.date.fromisoformat(r["receipt_date_local"])
    if date > dt.date.today()+dt.timedelta(days=1):
        raise ValueError("future_receipt")
    stamp=dt.time.fromisoformat(r["receipt_time_local"])
    if stamp.tzinfo is not None:
        raise ValueError("invalid_time")
    fiscal=r["fiscal"]
    key=tuple(fiscal[k] for k in ("fn","fd","fpd"))
    if not all(isinstance(v,str) and re.fullmatch(r"\d{1,24}",v) for v in key):
        raise ValueError("invalid_fiscal_data")
    typ=r["type"]
    if typ not in ("purchase","return"):
        raise ValueError("unsupported_type")
    amount=kopecks(r["total"],positive=True)
    if kopecks(r["items_sum"])!=amount:
        raise ValueError("sum_mismatch")
    raw=r["items"]
    if not isinstance(raw,list) or not 1<=len(raw)<=1000:
        raise ValueError("invalid_items")
    items=[]
    for i,item in enumerate(raw,1):
        name=item["name"]; unit=item["unit"]; qty=item["quantity"]
        if not isinstance(name,str) or not name.strip() or len(name)>500 or not isinstance(unit,str) or not unit.strip() or len(unit)>80:
            raise ValueError("invalid_item")
        if not isinstance(qty,str) or not re.fullmatch(r"\d+(?:\.\d+)?",qty) or Decimal(qty)<=0:
            raise ValueError("invalid_quantity")
        kopecks(item["unit_price"]); kopecks(item["line_total"])
        items.append({"line_number":i,"name":name,"unit":unit,"quantity":qty,"unit_price":item["unit_price"],"line_total":item["line_total"]})
    if sum(kopecks(x["line_total"]) for x in items)!=amount:
        raise ValueError("sum_mismatch")
    if merchant_config(store)[0] in {"Газ отдельно","Электроэнергия","Вода и водоотведение","Вывоз мусора"}:
        utilities=set()
        for item in items:
            text=normalized(item["name"])
            for category, terms in (
                ("Газ отдельно",("газоснабжение","природныйгаз")),
                ("Электроэнергия",("электроэнергия","электроснабжение")),
                ("Вода и водоотведение",("водоснабжение","водоотведение","холоднаявода","горячаявода")),
                ("Вывоз мусора",("обращениестко","вывозмусора")),
            ):
                if any(term in text for term in terms):utilities.add(category)
        if utilities and utilities!={merchant_config(store)[0]}:
            raise ValueError("mixed_utility_receipt")
    paid=r.get("payment_confirmed") is True
    payload={"store":store,"receipt_date_local":date.isoformat(),"receipt_time_local":stamp.isoformat(),
             "currency":"RUB","type":typ,"fiscal":dict(zip(("fn","fd","fpd"),key)),
             "total":r["total"],"items_sum":r["items_sum"],"items":items,"payment_confirmed":paid,
             "mail_source":r.get("mail_source") if r.get("mail_source") in {"yandex","gmail"} else "unknown"}
    return key,payload,amount


def event(c, key, status, note):
    # Duplicate and ordinary unpaid-bill notifications are intentionally silent.
    silent=status in {"duplicate","bill_not_payment","link_only","notification_only","out_of_scope"}
    c.execute("INSERT INTO receipt_events(event_key,status,note,notified_at) VALUES (?,?,?,CASE WHEN ? THEN CURRENT_TIMESTAMP END)",
              (key,status,note,silent))


def date_window(date):
    return [(date+dt.timedelta(days=i)).strftime("%d.%m.%Y") for i in range(-3,4)]


def nearby(c, date):
    days=date_window(date)
    return c.execute("""SELECT t.id,t.amount,t.comment,t.operation_date,t.import_id,
      EXISTS(SELECT 1 FROM receipt_records r WHERE r.transaction_id=t.id) AS linked
      FROM transactions t WHERE t.type='expense' AND t.operation_date IN (?,?,?,?,?,?,?)""",days).fetchall()


def existing_candidates(c, store, date, amount):
    rows=nearby(c,date)
    # Exact amount regardless of merchant is a weak collision; compatible merchant
    # at a different amount may be a combined payment. Neither is silently ignored.
    exact=[x for x in rows if round(x["amount"]*100)==amount]
    strong=[x for x in exact if merchant_matches(store,x["comment"]) and not x["linked"]]
    weak=[x for x in exact if not x["linked"] and (merchant_matches(store,x["comment"]) or x["operation_date"]==date.strftime("%d.%m.%Y"))]
    merchant=[x for x in rows if merchant_matches(store,x["comment"]) and not x["linked"] and x["operation_date"]==date.strftime("%d.%m.%Y")]
    return strong,weak,merchant


def record(c,key,r,amount,status,transaction_id=None,bank_id=None):
    c.execute("""INSERT INTO receipt_records(fn,fd,fpd,store,receipt_date,receipt_time,total_kopecks,
    receipt_type,payload,status,transaction_id,bank_import_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
      (*key,r["store"],r["receipt_date_local"],r["receipt_time_local"],amount,r["type"],
       json.dumps(r,ensure_ascii=False,separators=(",",":")),status,transaction_id,bank_id))


def new_expense(c,r,amount):
    category=merchant_config(r["store"])[0]
    row=c.execute("SELECT id FROM categories WHERE name=? AND is_active=1",(category,)).fetchone()
    if not row:
        return None
    d=dt.date.fromisoformat(r["receipt_date_local"]).strftime("%d.%m.%Y")
    return c.execute("""INSERT INTO transactions(type,amount,category_id,comment,operation_date)
     VALUES('expense',?,?,?,?)""",(amount/100,row["id"],f"Чек | {r['store']}",d)).lastrowid


def import_batch(c, records):
    """Call under BEGIN IMMEDIATE; each event/fiscal key persists once."""
    groups=defaultdict(list)
    result=defaultdict(int)
    seen={}
    documents={}
    for eid, raw in records:
        if not EVENT_RE.fullmatch(eid):
            raise ValueError("invalid_event_key")
        if c.execute("SELECT 1 FROM receipt_events WHERE event_key=?",(eid,)).fetchone():
            result["already_seen"]+=1
            continue
        if not isinstance(raw,dict) or raw.get("detail_status")!="complete":
            status=raw.get("detail_status","invalid") if isinstance(raw,dict) else "invalid"
            if not isinstance(status,str) or not re.fullmatch(r"[a-z_]{1,50}",status):
                status="invalid"
            disposition=status if status in {"bill_not_payment","link_only","notification_only","out_of_scope"} else "review"
            event(c,eid,disposition,status)
            result[disposition]+=1
            continue
        try:
            key,r,amount=validate(raw)
        except (ValueError,TypeError,KeyError,ArithmeticError,AttributeError):
            event(c,eid,"review","invalid_or_unsupported_receipt")
            result["review"]+=1
            continue
        prev=c.execute("SELECT total_kopecks,store,receipt_type FROM receipt_records WHERE fn=? AND fd=? AND fpd=?",key).fetchone()
        if prev or key in seen:
            same=(tuple(prev) if prev is not None else seen[key])==(amount,r["store"],r["type"])
            event(c,eid,"duplicate" if same else "review","fiscal_duplicate" if same else "fiscal_conflict")
            result["duplicate" if same else "review"]+=1
            continue
        document=key[:2]
        other=c.execute("SELECT fpd FROM receipt_records WHERE fn=? AND fd=?",document).fetchone()
        if (other is not None and other[0]!=key[2]) or (document in documents and documents[document]!=key[2]):
            event(c,eid,"review","fiscal_conflict");result["review"]+=1
            continue
        documents[document]=key[2]
        seen[key]=(amount,r["store"],r["type"])
        if r["type"]!="purchase" or not r["payment_confirmed"]:
            record(c,key,r,amount,"review")
            event(c,eid,"review",f"{r['store']}: {r['total']} ₽; возврат или оплата не подтверждена")
            result["review"]+=1
            continue
        # The food/delivery/service fiscal receipts of one payment may share a minute.
        group=(r["store"],r["receipt_date_local"],r["receipt_time_local"][:5]) if r["store"]=="Яндекс Еда" else key
        groups[group].append((eid,key,r,amount))
    for group in groups.values():
        store=group[0][2]["store"]
        date=dt.date.fromisoformat(group[0][2]["receipt_date_local"])
        total=sum(x[3] for x in group)
        strong,weak,merchant=existing_candidates(c,store,date,total)
        # Unique compatible total may cover a single receipt or multiple fiscal components.
        competing_components = len(group)>1 and any(
            x["id"] != strong[0]["id"]
            for _,_,_,component in group
            for x in existing_candidates(c,store,date,component)[0]
        ) if strong else False
        if len(strong)==len(weak)==1 and not competing_components:
            target=strong[0]
            for eid,key,r,amount in group:
                record(c,key,r,amount,"matched",target["id"],target["import_id"])
                event(c,eid,"matched",f"{r['receipt_date_local']} | {store} | {merchant_config(store)[0]} | {r['total']} ₽; сопоставлено с расходом #{target['id']}")
                result["matched"]+=1
            continue
        for eid,key,r,amount in group:
            s,w,m=existing_candidates(c,store,date,amount)
            if len(s)==len(w)==1 and not (len(group)>1 and weak):
                target=s[0]; status="matched"; tid=target["id"]; bank_id=target["import_id"]
            elif weak or merchant or w or m:
                status="review"; tid=bank_id=None
            else:
                tid=new_expense(c,r,amount); bank_id=None; status="imported" if tid else "review"
            record(c,key,r,amount,status,tid,bank_id)
            event(c,eid,status,f"{r['receipt_date_local']} | {store} | {merchant_config(store)[0]} | {r['total']} ₽; "+(f"расход #{tid}" if tid else "требуется проверка"))
            result[status]+=1
    return dict(result)


def regular_credit_candidates(c, operation, date, amount):
    # A same-size payment is not by itself proof of the same loan.
    description=operation.description.casefold()
    alfa=bool(re.search(r"\b(?:альфа[\s‑–—-]*банк|alfa[\s‑–—-]*bank)\b",description))
    component=bool(re.search(r"процент|основн\w*\s+долг|principal|interest",description))
    credit=component or bool(re.search(r"кредит|погашени\w*\s+(?:долг|задолженност)",description))
    if operation.category!="Кредит" and not (alfa and credit):
        return [],()
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='regular_payment_expenses'").fetchone():
        return [],()
    period=date.strftime("%Y-%m")
    rows=c.execute("""SELECT e.period,e.confirmed,e.transaction_id,t.type,t.amount,t.import_id,cat.name AS tx_category
        FROM regular_payment_expenses e JOIN regular_payments p ON p.id=e.payment_id
        LEFT JOIN transactions t ON t.id=e.transaction_id LEFT JOIN categories cat ON cat.id=t.category_id
        WHERE p.title=? AND (e.period=? OR substr(t.operation_date,4)=?)""",
        (CREDIT_PAYMENT_TITLE,period,date.strftime("%m.%Y"))).fetchall()
    possible=[r for r in rows if (alfa and credit) or component or r["amount"] is None or round(r["amount"]*100)==amount]
    if not possible:
        return [],()
    claimed={tid for r in c.execute("SELECT transaction_ids FROM receipt_bank_reconciliations WHERE status='matched'")
             for tid in json.loads(r["transaction_ids"])}
    chosen=()
    if len(possible)==1 and alfa and credit and not component and operation.category=="Кредит":
        r=possible[0]
        if (r["confirmed"] and r["period"]==period and r["type"]=="expense" and r["tx_category"]=="Кредит"
                and r["amount"] is not None and round(r["amount"]*100)==amount and r["import_id"] is None
                and r["transaction_id"] not in claimed):
            chosen=(r["transaction_id"],)
    return [r["transaction_id"] for r in possible],chosen


def reconcile_bank(c,import_id,ordinal,operation):
    """Match independently recorded fiscal receipts or recurring credit; review ambiguity."""
    date=dt.datetime.strptime(operation.operation_date,"%d.%m.%Y").date()
    amount=round(operation.amount*100)
    rows=c.execute("""SELECT r.*,t.amount AS tx_amount,t.comment AS tx_comment,t.import_id
      FROM receipt_records r JOIN transactions t ON t.id=r.transaction_id
      WHERE r.receipt_type='purchase' AND r.status IN ('matched','imported')
      AND r.receipt_date BETWEEN ? AND ?""",((date-dt.timedelta(days=3)).isoformat(),(date+dt.timedelta(days=3)).isoformat())).fetchall()
    # Group by actual ledger transaction, never by duplicate fiscal-record totals.
    compatible={r["transaction_id"]:r for r in rows if merchant_matches(r["store"],operation.description)}
    candidates=[]
    for tid,r in compatible.items():
        if round(r["tx_amount"]*100)==amount:
            candidates.append((tid,))
    groups=defaultdict(set)
    for tid,r in compatible.items():
        if r["store"]=="Яндекс Еда":
            groups[(r["store"],r["receipt_date"],r["receipt_time"][:5])].add(tid)
    for ids in groups.values():
        if len(ids)>1 and sum(round(compatible[i]["tx_amount"]*100) for i in ids)==amount:
            candidates.append(tuple(sorted(ids)))
    exact_weak={r["transaction_id"] for r in rows if round(r["tx_amount"]*100)==amount and (r["receipt_date"]==date.isoformat() or r["transaction_id"] in compatible)}
    same_day={tid for tid,r in compatible.items() if r["receipt_date"]==date.isoformat()}
    candidates=list(dict.fromkeys(candidates))
    regular,regular_match=regular_credit_candidates(c,operation,date,amount)
    if regular:
        # A fiscal candidate competing with a regular payment is never silently selected.
        chosen=regular_match if not (candidates or same_day or exact_weak) else ()
        status="matched" if chosen else "review"
        c.execute("INSERT INTO receipt_bank_reconciliations VALUES(?,?,?,?,?)",
          (import_id,ordinal,status,json.dumps(chosen),json.dumps({"kind":"regular_credit","date":operation.operation_date,
           "amount_kopecks":amount,"category":operation.category,"candidates":sorted(set(regular)|set(compatible)|exact_weak)},ensure_ascii=False)))
        return "matched_regular" if chosen else "review"
    if not candidates and not same_day and not exact_weak:
        return None
    chosen=candidates[0] if len(candidates)==1 else ()
    # Already reconciled with another bank statement/manual bank transaction:
    # review rather than silently claiming the same expense twice.
    if chosen and any(compatible[i]["bank_import_id"] is not None or compatible[i]["import_id"] is not None for i in chosen):
        chosen=()
    if chosen and exact_weak.difference(chosen):
        chosen=()
    status="matched" if chosen else "review"
    c.execute("INSERT INTO receipt_bank_reconciliations VALUES(?,?,?,?,?)",
      (import_id,ordinal,status,json.dumps(chosen),json.dumps({"date":operation.operation_date,"amount_kopecks":amount,"category":operation.category,"candidates":sorted(set(compatible)|exact_weak)},ensure_ascii=False)))
    if chosen:
        for i in chosen:
            c.execute("UPDATE receipt_records SET bank_import_id=? WHERE transaction_id=?",(import_id,i))
    return status


def rollback_bank_receipts(c,import_id):
    # Ledger expenses that have independent fiscal evidence must survive bank rollback.
    c.execute("""UPDATE transactions SET import_id=NULL,comment='Чек | '||
       (SELECT store FROM receipt_records WHERE transaction_id=transactions.id LIMIT 1)
       WHERE import_id=? AND EXISTS(SELECT 1 FROM receipt_records WHERE transaction_id=transactions.id)""",(import_id,))
    c.execute("UPDATE receipt_records SET bank_import_id=NULL WHERE bank_import_id=?",(import_id,))
    c.execute("DELETE FROM receipt_bank_reconciliations WHERE import_id=?",(import_id,))


def load_spool(directory, known=()):
    records=[]
    if not Path(directory).is_dir():raise ValueError("spool_missing")
    for p in sorted(Path(directory).glob("*.json")):
        if p.stem in known or not EVENT_RE.fullmatch(p.stem) or p.is_symlink():
            continue
        try:
            if p.stat().st_size>CAP: raise ValueError("oversized")
            records.append((p.stem,json.loads(p.read_text(encoding="utf-8"))))
        except (ValueError,UnicodeError):
            records.append((p.stem,{"detail_status":"invalid_spool"}))
    return records


def import_spool(directory, *, db_path=None, dry_run=False):
    c=sqlite3.connect(Path(db_path).resolve().as_uri()+"?mode=rw",uri=True) if db_path else get_connection()
    c.row_factory=sqlite3.Row
    try:
        c.execute("BEGIN IMMEDIATE")
        migrate_receipts(c)
        known={r[0] for r in c.execute("SELECT event_key FROM receipt_events")}
        result=import_batch(c,load_spool(directory,known))
        if dry_run:c.rollback()
        else:c.commit()
        return result
    except BaseException:
        c.rollback();raise
    finally:
        c.close()


def pending_notifications(limit=30):
    with closing(get_connection()) as c:
        return [dict(r) for r in c.execute("SELECT event_key,status,note FROM receipt_events WHERE notified_at IS NULL ORDER BY created_at,event_key LIMIT ?",(limit,))]


def notified(keys):
    with closing(get_connection()) as c, c:
        c.executemany("UPDATE receipt_events SET notified_at=CURRENT_TIMESTAMP WHERE event_key=?",[(k,) for k in keys])


def review_list(limit=15):
    with closing(get_connection()) as c:
        rows=[f"{r['event_key']}: {r['note']}" for r in c.execute("SELECT event_key,note FROM receipt_events WHERE status='review' ORDER BY created_at DESC LIMIT ?",(limit,))]
        rows += [f"bank:{r['import_id']}:{r['ordinal']}: {r['detail']}" for r in c.execute("SELECT import_id,ordinal,detail FROM receipt_bank_reconciliations WHERE status='review' ORDER BY import_id DESC LIMIT ?",(limit,))]
        return rows


def mark_review_done(key):
    """Mark manually reconciled review as resolved; never creates an expense."""
    with closing(get_connection()) as c, c:
        bank=re.fullmatch(r"bank:(\d+):(\d+)",key)
        if bank:
            return c.execute("UPDATE receipt_bank_reconciliations SET status='resolved' WHERE import_id=? AND ordinal=? AND status='review'",tuple(map(int,bank.groups()))).rowcount==1
        if not EVENT_RE.fullmatch(key):return False
        return c.execute("UPDATE receipt_events SET status='resolved',notified_at=CURRENT_TIMESTAMP WHERE event_key=? AND status='review'",(key,)).rowcount==1


if __name__=="__main__":
    parser=argparse.ArgumentParser(description="Preview or import a private receipt spool into an explicit SQLite copy")
    parser.add_argument("--db",required=True)
    parser.add_argument("--spool",required=True)
    parser.add_argument("--apply",action="store_true",help="write to the supplied database; default rolls back")
    args=parser.parse_args()
    print(json.dumps(import_spool(args.spool,db_path=args.db,dry_run=not args.apply),ensure_ascii=False))
