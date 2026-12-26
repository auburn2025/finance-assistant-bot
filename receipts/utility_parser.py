"""Parse specific utility-provider formats, never infer a payment from a bill."""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import re
from decimal import Decimal
from html.parser import HTMLParser
from zoneinfo import ZoneInfo
from email.utils import parseaddr, parsedate_to_datetime

SENDERS = {
    "inbox@astrc.ru": "astrc",
    "delivery@smfd.rt.ru": "rostelecom",
    "no-reply@abr-region.ru": "my_gas",
    "no-reply.astrakhan@epd.online": "gas_invoice_link",
}
PROVIDERS = {"astrc": "Астраханский расчётный центр",
             "rostelecom": "Ростелеком", "my_gas": "Газпром межрегионгаз Астрахань",
             "gas_invoice_link": "Газпром межрегионгаз Астрахань"}
UNITS = {"Электроэнергия": "кВт·ч", "Газ": "м³", "Вода": "м³", "ТКО": "м³"}
SERVICES = {"Электроснабжение": "Электроэнергия", "Обращение с ТКО": "ТКО"}
DATE = r"\d{2}\.\d{2}\.\d{4}"
MONEY = r"-?\d{1,3}(?:[ \xa0]\d{3})*[,\.]\d{2}|-?\d+[,\.]\d{2}"
MONTHS = {"январ":1,"феврал":2,"март":3,"апрел":4,"ма":5,"июн":6,
          "июл":7,"август":8,"сентябр":9,"октябр":10,"ноябр":11,"декабр":12}


def one(pattern, text, flags=0):
    m=re.search(pattern,text,flags)
    if not m:raise ValueError("required_field_missing")
    return m


def key(salt, *parts):
    return hmac.new(salt,"\x1f".join(parts).encode(),hashlib.sha256).hexdigest()


def number(value):
    s=re.sub(r"\s+","",str(value)).replace(",",".")
    if not re.fullmatch(r"-?\d{1,12}(?:\.\d{1,8})?",s):raise ValueError("invalid_number")
    return Decimal(s)


def money(value):
    d=number(value)*100
    if d != d.to_integral_value():raise ValueError("fractional_kopecks")
    return int(d)


def date(value):
    return dt.datetime.strptime(value,"%d.%m.%Y").date().isoformat()


def received(msg):
    d=parsedate_to_datetime(str(msg["Date"]))
    if d.tzinfo is None:raise ValueError("mail_date_without_timezone")
    return d.astimezone(ZoneInfo("Europe/Moscow")).date().isoformat()


def printed_period(text, pattern):
    m=one(pattern,text,re.I)
    month=next((v for k,v in MONTHS.items() if m[1].casefold().startswith(k)),None)
    if not month:raise ValueError("unknown_month")
    return dt.date(int(m[2]),month,1).strftime("%Y-%m")


def period_from_subject(subject):
    m=re.search(r"Квитанция\s+за\s+(\d{2})\.(\d{4})",subject,re.I)
    if m:return dt.date(int(m[2]),int(m[1]),1).strftime("%Y-%m")
    m=one(r"Сч[её]т\s+от\s+ПАО\s+«Ростелеком»\s+за\s+([а-яё]+)\s+(\d{4})",subject,re.I)
    month=next((v for k,v in MONTHS.items() if m[1].casefold().startswith(k)),None)
    if not month:raise ValueError("unknown_month")
    return dt.date(int(m[2]),month,1).strftime("%Y-%m")


def decimal_text(x):
    return format(number(x),"f")


class Plain(HTMLParser):
    def __init__(self):super().__init__();self.out=[]
    def handle_data(self,d):self.out.append(d)
    def handle_starttag(self,t,a):
        if t in {"br","tr","p","div","td"}:self.out.append("\n")
    def handle_endtag(self,t):
        if t in {"p","td","tr","div"}:self.out.append("\n")


def mail_text(msg):
    # Prefer the source HTML view: cells are labelled, and no hyperlinks are followed.
    for mime in ("text/html","text/plain"):
        for p in msg.walk():
            if p.get_content_type()!=mime:continue
            t=p.get_content()
            if mime=="text/html":
                x=Plain();x.feed(t);t="".join(x.out)
            if t.strip():return t
    raise ValueError("body_missing")


def labels(text):
    lines=[" ".join(l.split()) for l in text.splitlines() if l.strip()]
    return {l:lines[i+1] for i,l in enumerate(lines[:-1])}


def gas_reading(msg,salt):
    v=labels(mail_text(msg))
    account=one(r"^\d{5,20}$",v.get("Лицевой счет",""))[0]
    serial=one(r"^[A-Za-zА-Яа-я0-9-]{3,30}$",v.get("Серийный номер",""))[0]
    provider=v.get("Поставщик услуг","").casefold()
    if "межрегионгаз" not in provider:raise ValueError("provider_mismatch")
    old,new,usage=[number(v.get(k,"")) for k in ("Предыдущие показания","Текущие показания","Расход")]
    if old<0 or new<old or new-old!=usage:raise ValueError("reading_mismatch")
    day=date(one(DATE,v.get("Дата операции",""))[0])
    if day>received(msg):raise ValueError("future_reading")
    ak=key(salt,"gas",account)
    return {"utility":"Газ","provider":PROVIDERS["my_gas"],"account_key":ak,
            "meter_key":key(salt,"gas",account,serial),"reading_date":day,
            "value":format(new,"f"),"unit":"м³","previous_value":format(old,"f"),
            "consumption":format(usage,"f"),"method":"submitted","source":"my_gas"}


def astrc_bills(text,period,mail_date,salt):
    # Fixed-layout PDF: provider summary and the service accrual table are independent sections.
    if printed_period(text,r"Платежный документ за\s+([а-яё]+)\s+(\d{4})")!=period:raise ValueError("period_mismatch")
    head,detail=text.split("Информация о начислениях",1)
    detail=detail.split("*Указывается объем",1)[0]
    # Do not let an unexpected account or unsupported service silently disappear.
    groups=list(re.finditer(r"(?m)^\s*(Электроснабжение|Обращение с ТКО)\s+Лицевой сч[её]т:\s*(\d{5,20})\s*$",head))
    if not groups:raise ValueError("provider_summary_missing")
    expected=one(r"Итого к оплате с учетом пени:\s*("+MONEY+r")\s*р",head,re.I)
    bills=[]; readings=[]
    for i,m in enumerate(groups):
        label,account=m[1],m[2]; utility=SERVICES[label]
        block=head[m.end():groups[i+1].start() if i+1<len(groups) else len(head)]
        # Columns are printed with large whitespace separation. A bank-routing line may precede the money.
        balance=[]
        for l in block.splitlines():
            found=re.search(r"\s{2,}("+MONEY+r")\s{2,}("+MONEY+r")\s{2,}("+MONEY+r")\s*$",l)
            if found:balance.append(tuple(money(found[j]) for j in (1,2,3)))
        if len(balance)!=1:raise ValueError("ambiguous_provider_balance")
        opening,due,penalty=balance[0]
        if due<0 or penalty<0:raise ValueError("invalid_due")
        rows=[l for l in detail.splitlines() if re.match(r"^\s*"+re.escape(label)+r"\s{2,}",l)]
        if len(rows)!=1:raise ValueError("ambiguous_service_accrual")
        parts=re.split(r"\s{2,}",rows[0].strip())
        # Preserve assessed volume, basis and final accrual; no guessed payment.
        if len(parts)<7:raise ValueError("service_columns_missing")
        volume=one(r"^([\d.,]+)\(([1-5])\)$",parts[3])
        tariff=one(r"^([\d.,]+)(?:\*+)?$",parts[4])
        basis={"1":"norm","2":"meter","3":"average","4":"building_meter","5":"annual_norm"}[volume[2]]
        ak=key(salt,"astrc",label,account)
        pay_label="ЭЭ" if utility=="Электроэнергия" else "ТКО"
        pay_date=re.search(r"Дата последней оплаты "+pay_label+r":\s*("+DATE+r")",head,re.I)
        pay_amt=re.search(r"Сумма последней оплаты "+pay_label+r":\s*("+MONEY+r")\s*р",head,re.I)
        if bool(pay_date)!=bool(pay_amt):raise ValueError("partial_payment_evidence")
        bills.append({"utility":utility,"provider": "Астраханская энергосбытовая компания" if utility=="Электроэнергия" else "ЭкоЦентр",
                      "account_key":ak,"period":period,"received_date":mail_date,"document_date":None,"due_date":None,
                      "opening_debt_kopecks":opening,"charged_kopecks":money(parts[-1]),
                      "paid_kopecks":None,"closing_debt_kopecks":None,"due_kopecks":due,
                      "penalty_kopecks":penalty,"last_payment_date":date(pay_date[1]) if pay_date else None,
                      "last_payment_kopecks":money(pay_amt[1]) if pay_amt else None,"volume":decimal_text(volume[1]),
                      "volume_unit":UNITS[utility],"volume_basis":basis,"tariff":decimal_text(tariff[1]),"source":"astrc"})
        if utility=="Электроэнергия":
            meter=one(r"(?m)^\s*ЭЭ\s+\S+\s+(\S+)\s+"+DATE+r"\s+("+DATE+r")\s+([\d.,]+)\s*\(([1-4])\)",text)
            rd=date(meter[2])
            if rd>mail_date or number(meter[3])<0:raise ValueError("invalid_meter_reading")
            readings.append({"utility":utility,"provider":bills[-1]["provider"],"account_key":ak,
                             "meter_key":key(salt,"astrc",account,meter[1]),"reading_date":rd,
                             "value":decimal_text(meter[3]),"unit":"кВт·ч","previous_value":None,"consumption":None,
                             "method":{"1":"submitted","2":"control","3":"installation","4":"management"}[meter[4]],"source":"astrc"})
    if sum(b["due_kopecks"]+b["penalty_kopecks"] for b in bills)!=money(expected[1]):
        raise ValueError("bill_due_total_mismatch")
    return bills,readings


def rostelecom_bill(text,period,mail_date,salt):
    account=one(r"Лицевой сч[её]т:\s*(\d{5,20})",text,re.I)[1]
    issue=date(one(r"Дата формирования сч[её]та:\s*("+DATE+r")",text,re.I)[1])
    due_date=date(one(r"Оплатить до:\s*("+DATE+r")",text,re.I)[1])
    if due_date<issue or printed_period(text,r"Сч[её]т за\s+([а-яё]+)\s+(\d{4})")!=period:raise ValueError("invalid_bill_date_or_period")
    bill_due=one(r"К оплате:\s*([\d ]+)\s*руб\.\s*(\d{2})\s*коп\.",text,re.I)
    due=int(bill_due[1].replace(" ",""))*100+int(bill_due[2])
    table=text.split("Подробнее о начислениях",1)[0]
    m=one(r"(?m)^\s*Итого\s{2,}("+MONEY+r")\s{2,}("+MONEY+r")\s{2,}("+MONEY+r")\s{2,}("+MONEY+r")\s*$",table)
    # Rostelecom prints positive credit, negative debt. Convert to positive debt convention.
    opening,charged,paid,closing=money(m[1]),money(m[2]),money(m[3]),money(m[4])
    if opening-charged+paid!=closing or due!=max(0,-closing):raise ValueError("bill_balance_mismatch")
    return {"utility":"Интернет и ТВ","provider":PROVIDERS["rostelecom"],"account_key":key(salt,"rt",account),
            "period":period,"received_date":mail_date,"document_date":issue,"due_date":due_date,
            "opening_debt_kopecks":-opening,"charged_kopecks":charged,"paid_kopecks":paid,
            "closing_debt_kopecks":-closing,"due_kopecks":due,"penalty_kopecks":None,
            "last_payment_date":None,"last_payment_kopecks":None,
            "volume":None,"volume_unit":None,"volume_basis":None,"tariff":None,"source":"rostelecom"}


def parse_message(msg,salt,pdf_to_text):
    sender=parseaddr(str(msg.get("From","")))[1].casefold()
    source=SENDERS.get(sender)
    subject=str(msg.get("Subject",""))
    if source=="my_gas" and subject.casefold()=="информация о передаче показаний":
        return {"source":source,"status":"complete","bills":[],"readings":[gas_reading(msg,salt)]}
    if source=="gas_invoice_link" and "платежный документ на оплату газа" in subject.casefold():
        # shortcut: issuer sends a short private link; do not follow it automatically, upgrade after trusted PDF retrieval is verified.
        return {"source":source,"status":"link_only","received_date":received(msg)}
    if not (source=="astrc" and re.match(r"Квитанция\s+за",subject,re.I) or
            source=="rostelecom" and re.match(r"Сч[её]т\s+от\s+ПАО\s+«Ростелеком»",subject,re.I)):
        return None
    pdfs=[p.get_payload(decode=True) for p in msg.walk() if p.get_content_type()=="application/pdf"]
    if len(pdfs)!=1 or not pdfs[0] or not pdfs[0].startswith(b"%PDF-") or len(pdfs[0])>4_000_000:
        raise ValueError("pdf_missing_or_ambiguous")
    text=pdf_to_text(pdfs[0]);period=period_from_subject(subject);mail_date=received(msg)
    if source=="astrc":bills,readings=astrc_bills(text,period,mail_date,salt)
    else:bills,readings=[rostelecom_bill(text,period,mail_date,salt)],[]
    return {"source":source,"status":"complete","bills":bills,"readings":readings}
