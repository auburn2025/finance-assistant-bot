"""Fixed read-only finance analytics over a minimal SQLite snapshot."""
from __future__ import annotations

import datetime as dt
import json
import re
from collections import defaultdict, Counter
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import sqlite3

try:
    from .categories import classify, normalize, VERSION
except ImportError:
    from categories import classify, normalize, VERSION


def connect(path):
    c=sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=10)
    c.execute("PRAGMA query_only=ON")
    c.row_factory=sqlite3.Row
    return c


def bounds(start, end):
    if not all(isinstance(x,str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}",x) for x in (start,end)):
        raise ValueError("use YYYY-MM-DD dates")
    a,b=dt.date.fromisoformat(start),dt.date.fromisoformat(end)
    if a>b or (b-a).days>366*5:raise ValueError("use an inclusive interval of no more than five years")
    return a.isoformat(),b.isoformat()


def paging(limit,offset):
    if not 1<=limit<=100 or not 0<=offset<=1000000:
        raise ValueError("limit 1–100, offset 0–1000000")


def cents(value):
    v=Decimal(str(value))*100
    if not v.is_finite():raise ValueError("invalid amount")
    return int(v.quantize(Decimal("1"),rounding=ROUND_HALF_UP))


def exact_cents(value):
    v=Decimal(str(value))*100
    if not v.is_finite() or v!=v.to_integral_value():raise ValueError("invalid receipt money")
    return int(v)


def rub(value):
    return format(Decimal(value)/100,".2f")


def has_table(c,name):
    return c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(name,)).fetchone() is not None


def metadata(c):
    return dict(c.execute("SELECT key,value FROM snapshot_meta")) if has_table(c,"snapshot_meta") else {"generated_at_utc":"unknown"}


def iso(column):
    # Existing ledger dates are DD.MM.YYYY; fiscal receipt and meter dates are ISO.
    return f"(CASE WHEN substr({column},3,1)='.' THEN substr({column},7,4)||'-'||substr({column},4,2)||'-'||substr({column},1,2) ELSE {column} END)"


def ledger(c,start,end):
    date=iso("t.operation_date")
    return [dict(r) for r in c.execute(f"""SELECT t.id,t.type,t.amount,{date} AS operation_date,
       COALESCE(a.name,'Без категории') AS category,t.merchant_hint,
       COALESCE(si.statement_type,CASE WHEN EXISTS(
         SELECT 1 FROM receipt_records rr WHERE rr.transaction_id=t.id AND rr.status IN ('matched','imported','settlement')
       ) THEN 'receipt' ELSE 'manual' END) AS source
       FROM transactions t LEFT JOIN categories a ON a.id=t.category_id
       LEFT JOIN statement_imports si ON si.id=t.import_id
       WHERE {date} BETWEEN ? AND ? ORDER BY {date},t.id""",(start,end))]


def meter_status(c):
    status=metadata(c).get("meter_readings_status","not_recorded")
    if status=="available" and not has_table(c,"meter_readings"):status="not_recorded"
    return status


def effective_receipts(c,start,end,basis="receipt"):
    """Resolve linked settlement vs advance and validate all printed line amounts."""
    if basis not in ("receipt","ledger"):raise ValueError("invalid basis")
    if basis=="receipt":
        select_ids="SELECT transaction_id FROM receipt_records WHERE receipt_date BETWEEN ? AND ?"
    else:
        select_ids=f"SELECT id FROM transactions WHERE {iso('operation_date')} BETWEEN ? AND ?"
    source=c.execute(f"""SELECT r.*,t.amount AS ledger_amount,{iso('t.operation_date')} AS ledger_date
        FROM receipt_records r JOIN transactions t ON t.id=r.transaction_id
        WHERE t.type='expense' AND r.receipt_type='purchase' AND r.status IN ('imported','matched','settlement')
        AND r.transaction_id IN ({select_ids}) ORDER BY r.receipt_date,r.id""",(start,end)).fetchall()
    raw={r["id"]:dict(r) for r in source}
    for r in raw.values():
        try:r["p"]=json.loads(r["payload"])
        except (ValueError,TypeError):r["p"]={}
    warnings=Counter()
    valid={}; parsed_lines={}
    for r in raw.values():
        p=r["p"]
        try:
            if not isinstance(p,dict) or p.get("invalid_payload"):raise ValueError("invalid payload")
            if r["status"]!="settlement" and p.get("payment_confirmed") is not True:
                raise ValueError("not paid")
            if exact_cents(p["total"])!=r["total_kopecks"]:raise ValueError("header mismatch")
            lines=[]
            if not isinstance(p.get("items"),list) or not p["items"]:raise ValueError("no items")
            for i,x in enumerate(p["items"],1):
                name=x["name"];unit=x["unit"];qty=Decimal(str(x["quantity"]))
                if not isinstance(name,str) or not name.strip() or not isinstance(unit,str) or not unit.strip() or not qty.is_finite() or qty<=0:
                    raise ValueError("invalid item")
                price=exact_cents(x["unit_price"]);amount=exact_cents(x["line_total"])
                if price<0 or amount<0:raise ValueError("negative item")
                cat=classify(name,r["store"])
                lines.append({"receipt_id":r["id"],"transaction_id":r["transaction_id"],"receipt_date":r["receipt_date"],
                    "ledger_date":r["ledger_date"],"store":r["store"],"line_number":i,"name":name,
                    "normalized_name":normalize(name),"category":cat.category,"subcategory":cat.subcategory,
                    "classification_basis":cat.basis,"quantity":format(qty,"f"),"unit":unit,
                    "unit_price_kopecks":price,"unit_price_rub":rub(price),"line_amount_kopecks":amount,"line_amount_rub":rub(amount)})
            printed=sum(x["line_amount_kopecks"] for x in lines)
            if exact_cents(p["items_sum"])!=printed:raise ValueError("sum mismatch")
            delta=r["total_kopecks"]-printed
            if delta and not (p.get("adjustment_reason")=="user_reviewed_cash_fiscal_total_difference" and p.get("payment_method")=="cash" and p.get("unallocated_difference_kopecks")==delta and -99<=delta<0):
                raise ValueError("unapproved difference")
            if not delta and p.get("unallocated_difference_kopecks",0)!=0:raise ValueError("invalid difference")
            r["printed_total"]=printed;r["adjustment"]=delta
        except (ValueError,ArithmeticError,KeyError,AttributeError,TypeError):
            warnings["invalid_or_unverified_receipt"]+=1;continue
        valid[r["id"]]=r
        parsed_lines[r["id"]]=lines
    # A settlement only replaces a verified advance on the same ledger transaction.
    # Reject duplicate/over-combined settlements rather than inflate item expenditure.
    settlement_groups=defaultdict(list)
    excluded=set();suppressed=set()
    for r in valid.values():
        if r["status"]!="settlement":continue
        parent=valid.get(r["p"].get("settlement_of_receipt_id"))
        if not parent or parent["transaction_id"]!=r["transaction_id"] or parent["status"] not in ("imported","matched") or r["p"].get("payment_basis")!="advance_settlement":
            excluded.add(r["id"]);warnings["unlinked_settlement"]+=1
        else:settlement_groups[parent["id"]].append(r)
    for parent_id,children in settlement_groups.items():
        total=sum(r["total_kopecks"] for r in children)
        if total>valid[parent_id]["total_kopecks"]:
            excluded.update(r["id"] for r in children);warnings["settlement_exceeds_advance"]+=len(children)
        else:
            suppressed.add(parent_id)
            if total<valid[parent_id]["total_kopecks"]:warnings["partial_settlement"]+=1
    records=[];items=[]
    for r in valid.values():
        if r["id"] in excluded or r["id"] in suppressed:continue
        if basis=="receipt" and not start<=r["receipt_date"]<=end:continue
        records.append(r);items.extend(parsed_lines[r["id"]])
    return records,items,suppressed,warnings


def reconciliation(records,items,suppressed,warnings):
    ledger_amounts={r["transaction_id"]:cents(r["ledger_amount"]) for r in records}
    printed=sum(x["line_amount_kopecks"] for x in items)
    receipt_total=sum(r["total_kopecks"] for r in records)
    actual=sum(ledger_amounts.values())
    return {"effective_receipts":len(records),"linked_transactions":len(ledger_amounts),"item_rows":len(items),
            "excluded_advance_receipts":len(suppressed),"invalid_records":dict(warnings),
            "printed_item_total_rub":rub(printed),"fiscal_receipt_total_rub":rub(receipt_total),
            "linked_ledger_total_rub":rub(actual),"unallocated_reviewed_difference_rub":rub(receipt_total-printed),
            "ledger_minus_receipt_total_rub":rub(actual-receipt_total),
            "note":"Receipt item amounts are printed amounts, not extra expenses. Differences are shown separately, not allocated to products."}


def expense_summary(c,start,end):
    start,end=bounds(start,end)
    rows=ledger(c,start,end)
    receipts,items,suppressed,warnings=effective_receipts(c,start,end,"ledger")
    linked={r["transaction_id"] for r in receipts}
    cats=defaultdict(lambda:[0,0]);months=defaultdict(lambda:[0,0,0,0,0,0,0,0]);sources=defaultdict(lambda:[0,0])
    merchants=defaultdict(lambda:[0,0])
    inc=exp=0;expense_count=0;detail_amount=0
    for r in rows:
        amount=cents(r["amount"]);month=r["operation_date"][:7]
        if r["type"]=="income":
            inc+=amount;months[month][0]+=amount;months[month][5]+=1
            continue
        if r["type"]!="expense":continue
        exp+=amount;expense_count+=1
        cats[r["category"]][0]+=amount;cats[r["category"]][1]+=1
        months[month][1]+=amount;months[month][2]+=1
        sources[r["source"]][0]+=amount;sources[r["source"]][1]+=1
        if r["source"] not in ("manual","receipt"):
            months[month][6]+=1;months[month][7]+=amount
        if r["merchant_hint"]:
            merchants[r["merchant_hint"]][0]+=amount;merchants[r["merchant_hint"]][1]+=1
        if r["id"] in linked:
            months[month][3]+=1;months[month][4]+=amount;detail_amount+=amount
    return {"period":{"start":start,"end":end,"date_basis":"ledger operation date"},"currency":"RUB",
        "recorded_income_rub":rub(inc),"recorded_expenses_rub":rub(exp),"recorded_net_rub":rub(inc-exp),
        "expense_count":expense_count,"by_category":[{"category":k,"expense_count":v[1],"amount_rub":rub(v[0])} for k,v in sorted(cats.items(),key=lambda x:-x[1][0])],
        "by_month":[{"month":k,"income_rub":rub(v[0]),"expense_rub":rub(v[1]),"expenses":v[2],"detailed_expenses":v[3],"detailed_expenses_rub":rub(v[4]),"income_count":v[5],"bank_statement_expenses":v[6],"bank_statement_amount_rub":rub(v[7])} for k,v in sorted(months.items())],
        "by_source":[{"source":k,"expense_count":v[1],"amount_rub":rub(v[0])} for k,v in sorted(sources.items())],
        "by_known_bank_merchant_hint":[{"merchant":k,"expense_count":v[1],"amount_rub":rub(v[0])} for k,v in sorted(merchants.items(),key=lambda x:-x[1][0])],
        "detail_coverage":{"expense_count_with_receipts":len(linked),"expense_count_without_receipts":expense_count-len(linked),
          "expense_amount_with_receipts_rub":rub(detail_amount),"expense_amount_without_receipts_rub":rub(exp-detail_amount)},
        "receipt_reconciliation":reconciliation(receipts,items,suppressed,warnings),
        "snapshot":metadata(c),"warning":"Only recorded operations are represented, not current bank balances or all actual spending. Do not infer missing income or expenses."}


def selected_items(c,start,end,category=None,subcategory=None,store=None,query=None):
    start,end=bounds(start,end)
    receipts,items,suppressed,warnings=effective_receipts(c,start,end,"receipt")
    if any(v is not None and (not isinstance(v,str) or len(v)>200) for v in (category,subcategory,store,query)):
        raise ValueError("filters must be text of at most 200 characters")
    def keep(x):
        return (not category or normalize(x["category"])==normalize(category)) and (not subcategory or normalize(x["subcategory"])==normalize(subcategory)) and (not store or normalize(store) in normalize(x["store"])) and (not query or normalize(query) in x["normalized_name"])
    return [x for x in items if keep(x)],reconciliation(receipts,items,suppressed,warnings)


def item_details(c,start,end,category=None,subcategory=None,store=None,query=None,limit=30,offset=0):
    paging(limit,offset)
    rows,rec=selected_items(c,start,end,category,subcategory,store,query)
    return {"period":{"start":start,"end":end,"date_basis":"local receipt date"},
        "count":len(rows),"offset":offset,"next_offset":offset+limit if offset+limit<len(rows) else None,
        "items":rows[offset:offset+limit],"selected_printed_total_rub":rub(sum(x["line_amount_kopecks"] for x in rows)),
        "whole_period_reconciliation":rec,"classification_version":VERSION}


def item_summary(c,start,end,group_by="category",category=None,subcategory=None,store=None,query=None,limit=50,offset=0):
    paging(limit,offset)
    if group_by not in ("category","subcategory","product","store"):raise ValueError("invalid grouping")
    rows,rec=selected_items(c,start,end,category,subcategory,store,query)
    grouped={}
    for x in rows:
        if group_by=="product":k=(x["normalized_name"],normalize(x["unit"]),x["category"],x["subcategory"])
        elif group_by=="subcategory":k=(x["category"],x["subcategory"])
        else:k=(x[group_by],)
        d=grouped.setdefault(k,{"sample_name":x["name"],"amount_kopecks":0,"rows":0,"receipts":set(),"quantity":Decimal(0),
            "unit":x["unit"],"last_date":x["receipt_date"],"min_price":x["unit_price_kopecks"],"max_price":x["unit_price_kopecks"]})
        d["amount_kopecks"]+=x["line_amount_kopecks"];d["rows"]+=1;d["receipts"].add(x["receipt_id"]);d["quantity"]+=Decimal(x["quantity"])
        d["last_date"]=max(d["last_date"],x["receipt_date"]);d["min_price"]=min(d["min_price"],x["unit_price_kopecks"]);d["max_price"]=max(d["max_price"],x["unit_price_kopecks"])
    results=[]
    for k,d in grouped.items():
        out={"group":list(k),"amount_rub":rub(d["amount_kopecks"]),"item_rows":d["rows"],
             "receipt_count":len(d["receipts"]),"last_receipt_date":d["last_date"]}
        if group_by=="product":
            out.update({"printed_name_example":d["sample_name"],"unit":d["unit"],"quantity":format(d["quantity"],"f"),
                "min_printed_unit_price_rub":rub(d["min_price"]),"max_printed_unit_price_rub":rub(d["max_price"]),
                "weighted_printed_line_cost_per_unit_rub":format(Decimal(d["amount_kopecks"])/d["quantity"]/100,".2f")})
        results.append(out)
    results.sort(key=lambda r:(-Decimal(r["amount_rub"]),r["group"]))
    return {"period":{"start":start,"end":end,"date_basis":"local receipt date"},"group_by":group_by,"group_count":len(results),
       "groups":results[offset:offset+limit],"next_offset":offset+limit if offset+limit<len(results) else None,
       "selected_printed_total_rub":rub(sum(x["line_amount_kopecks"] for x in rows)),"whole_period_reconciliation":rec,
       "classification_version":VERSION,
       "note":"Product grouping uses normalized printed label and unit; different spellings or package sizes are not assumed to be the same SKU."}


UTILITIES={"Газ отдельно":"Газ","Электроэнергия":"Электроэнергия","Вода и водоотведение":"Вода и водоотведение","Вывоз мусора":"ТКО","Коммунальные услуги: свет, вода, мусор":"Неразделённые ЖКУ"}


def meter_readings(c,start,end,utility=None,limit=50,offset=0):
    start,end=bounds(start,end);paging(limit,offset)
    status=meter_status(c)
    if status!="available":
        return {"available":False,"status":status,"readings":[],"note":"No supported meter readings table is present. A reminder to submit readings is not a measured reading."}
    date=iso("reading_date")
    query=f"SELECT id,utility,{date} AS reading_date,value,unit,meter_key FROM meter_readings WHERE {date} BETWEEN ? AND ?"
    params=[start,end]
    if utility is not None and (not isinstance(utility,str) or len(utility)>100):raise ValueError("invalid utility filter")
    if utility is not None:query+=" AND utility=?";params.append(utility)
    all_rows=[dict(r) for r in c.execute(query+" ORDER BY reading_date,id",params)]
    return {"available":True,"status":"available","count":len(all_rows),"readings":all_rows[offset:offset+limit],
            "next_offset":offset+limit if offset+limit<len(all_rows) else None}


def utility_history(c,start,end):
    start,end=bounds(start,end)
    rows=ledger(c,start,end);g=defaultdict(lambda:[0,0])
    for r in rows:
        if r["type"]=="expense" and r["category"] in UTILITIES:
            k=(r["operation_date"][:7],UTILITIES[r["category"]]);g[k][0]+=cents(r["amount"]);g[k][1]+=1
    details,_=selected_items(c,start,end,category="Коммунальные услуги")
    d=defaultdict(lambda:[0,0])
    for x in details:
        k=(x["receipt_date"][:7],x["subcategory"]);d[k][0]+=x["line_amount_kopecks"];d[k][1]+=1
    return {"period":{"start":start,"end":end},"ledger_utility_expenses":[{"month":k[0],"utility":k[1],"amount_rub":rub(v[0]),"expenses":v[1]} for k,v in sorted(g.items())],
       "receipt_utility_lines":[{"month":k[0],"service":k[1],"printed_amount_rub":rub(v[0]),"item_rows":v[1]} for k,v in sorted(d.items())],
       "meter_readings":meter_readings(c,start,end,limit=30),
       "reminders":[dict(r) for r in c.execute("SELECT title,day_of_month FROM regular_payments WHERE is_active=1 AND (title LIKE '%показан%' OR title LIKE '%коммунальн%')")],
       "note":"Ledger and receipt subtotals are two views of the same expenses, not additive. Mixed old utility payments are not guessed or split."}


def budget_overview(c,month):
    if not isinstance(month,str) or not re.fullmatch(r"\d{4}-\d{2}",month):raise ValueError("use YYYY-MM")
    a=dt.date.fromisoformat(month+"-01");b=(a.replace(day=28)+dt.timedelta(days=4)).replace(day=1)-dt.timedelta(days=1)
    summary=expense_summary(c,a.isoformat(),b.isoformat())
    actual={x["category"]:cents(x["amount_rub"]) for x in summary["by_category"]}
    limits=[]
    for r in c.execute("SELECT c.name,b.monthly_limit FROM budget_limits b JOIN categories c ON c.id=b.category_id WHERE b.is_active=1 AND c.is_active=1 ORDER BY c.name"):
        limit=cents(r["monthly_limit"]);spent=actual.get(r["name"],0)
        limits.append({"category":r["name"],"limit_rub":rub(limit),"actual_rub":rub(spent),"remaining_rub":rub(limit-spent)})
    regular=[]
    for r in c.execute("SELECT p.title,p.day_of_month,p.amount,p.last_paid_at,c.name FROM regular_payments p LEFT JOIN categories c ON c.id=p.category_id WHERE p.is_active=1 ORDER BY p.day_of_month,p.id"):
        regular.append({"title":r["title"],"day_of_month":r["day_of_month"],"planned_amount_rub":rub(cents(r["amount"])) if r["amount"] is not None else None,"last_paid_at":r["last_paid_at"],"category":r["name"]})
    return {"month":month,"recorded_income_rub":summary["recorded_income_rub"],"recorded_expenses_rub":summary["recorded_expenses_rub"],
            "recorded_net_rub":summary["recorded_net_rub"],"limits":limits,"regular_payment_templates":regular,
            "savings_goals_recorded":False,"data_coverage":summary["detail_coverage"],"by_source":summary["by_source"],
            "note":"Regular payments are templates, not new expenses; do not assume future income, balance or monthly payments. Savings scenarios require explicit goals and complete income/expense coverage."}
