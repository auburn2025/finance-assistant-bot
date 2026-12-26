"""Private read-only mail receipts MCP for Yandex Mail and Gmail. Stdio only."""
import datetime as dt
import imaplib
import json
import os
import re
import ssl
from contextlib import contextmanager
from decimal import Decimal
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
from html.parser import HTMLParser
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

ROOT = Path(__file__).resolve().parent
SOURCES = {"ofdreceipt@beeline.ru": "beeline", "info@ofd-magnit.ru": "magnit", "noreply@sender.ozon.ru": "ozon", "noreply@ofd.ru": "ofd", "noreply@taxcom.ru": "taxcom", "noreply@check.yandex.ru": "yandex_ofd", "no-reply@ofd.yandex.ru": "yandex_ofd", "echeck@1-ofd.ru": "first_ofd", "noreply@saby.ru": "saby", "receipt@o-data.ru": "odata", "noreply@lenta.com": "lenta_copy", "inbox@astrc.ru": "utility_bill", "delivery@smfd.rt.ru": "telecom_bill"}
MCP = FastMCP("Mail Receipts — read only")
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
LIMIT_BYTES = 2 * 1024 * 1024
MONEY = re.compile(r"^\d+[.,]\d{2}$")
NUMBER = re.compile(r"^\d+(?:[.,]\d+)?$")
DATE = re.compile(r"^\d{2}\.\d{2}\.\d{4}$")
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()

class ReceiptText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "head"}:
            self.skip += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style", "head"} and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.parts.extend(s.strip() for s in data.splitlines() if s.strip() and s.strip("\u200c\u200b "))

def body_lines(message):
    part = message.get_body(preferencelist=("html", "plain"))
    if part is None:
        return []
    content = part.get_content()
    if part.get_content_type() == "text/html":
        parser = ReceiptText()
        parser.feed(content)
        return parser.parts
    return [s.strip() for s in content.splitlines() if s.strip()]

def after(lines, marker):
    try:
        return lines[lines.index(marker) + 1]
    except (ValueError, IndexError):
        return None

def decimal_string(value):
    return value.replace(",", ".") if value is not None else None

RUS_MONTHS = {"января":1,"февраля":2,"марта":3,"апреля":4,"мая":5,"июня":6,"июля":7,"августа":8,"сентября":9,"октября":10,"ноября":11,"декабря":12}

def money_value(s):
    value = str(s).replace("₽", "").replace(" ", "").replace("\xa0", "").replace(",", ".").strip()
    if not MONEY.fullmatch(value):
        raise ValueError("Invalid money")
    return value

def verified_receipt(provider, store, seller, date, time, kind, fiscal, total, items):
    if not items or not all(re.fullmatch(r"\d+", v or "") for v in fiscal.values()):
        return {"source": provider, "detail_status": "incomplete_fiscal_data"}
    if not re.fullmatch(r"\d{2}:\d{2}(?::\d{2})?", time or ""):
        return {"source": provider, "detail_status": "invalid_fiscal_data"}
    try:
        dt.date.fromisoformat(date)
        total = money_value(total)
        for i,row in enumerate(items,1):
            if not row.get("name") or not row.get("unit") or not NUMBER.fullmatch(row.get("quantity") or ""):
                raise ValueError("Missing or invalid item")
            row["unit_price"] = money_value(row["unit_price"])
            row["line_total"] = money_value(row["line_total"])
            row["line_number"] = i
        item_total = sum(Decimal(i["line_total"]) for i in items)
        if item_total != Decimal(total):
            return {"source": provider, "detail_status": "sum_mismatch"}
    except (ValueError, ArithmeticError, TypeError):
        return {"source": provider, "detail_status": "invalid_fiscal_data"}
    return {"source": provider, "detail_status": "complete", "store": store, "seller": seller, "receipt_date_local": date, "receipt_time_local": time, "currency": "RUB", "type":kind, "fiscal":fiscal,"total":total,"items_sum":format(item_total,".2f"),"items":items}

def parse_taxcom(lines):
    provider="taxcom"
    seller=next((x for x in lines[:30] if re.fullmatch(r'ООО\s+["«]Лента["»]',x,re.I)),None)
    if not seller:
        return {"source":provider,"detail_status":"store_not_supported"}
    kind=next((s for s in lines[:40] if re.fullmatch(r"ПРИХОД|ВОЗВРАТ ПРИХОДА",s,re.I)),None)
    stamp=next((re.fullmatch(r"(\d{2}\.\d{2}\.\d{2,4})\s+(\d{2}:\d{2}(?::\d{2})?)",s) for s in lines[:40] if re.fullmatch(r"(\d{2}\.\d{2}\.\d{2,4})\s+(\d{2}:\d{2}(?::\d{2})?)",s)),None)
    if not kind or not stamp:
        return {"source":provider,"detail_status":"incomplete_fiscal_data"}
    date,time=stamp.groups()
    try: date=dt.datetime.strptime(date,"%d.%m.%y" if len(date)==8 else "%d.%m.%Y").date().isoformat()
    except ValueError: return {"source":provider,"detail_status":"invalid_fiscal_data"}
    rows=[]
    for i,line in enumerate(lines):
        if line!="x":continue
        if not (i>=4 and i+2<len(lines) and NUMBER.fullmatch(lines[i-1]) and MONEY.fullmatch(lines[i+1]) and MONEY.fullmatch(lines[i+2])):
            return {"source":provider,"detail_status":"item_parse_error"}
        unit_i=i-2
        if re.fullmatch(r"\[М\+?\]",lines[unit_i]):unit_i-=1
        if unit_i<2 or lines[unit_i-1]!=";":
            return {"source":provider,"detail_status":"item_parse_error"}
        rows.append({"name":lines[unit_i-2],"unit":lines[unit_i],"quantity":decimal_string(lines[i-1]),"unit_price":lines[i+1],"line_total":lines[i+2]})
    if len(rows)!=lines.count("Признак предмета расчета"):
        return {"source":provider,"detail_status":"item_parse_error"}
    return verified_receipt(provider,"Лента",seller,date,time,"return" if "возврат" in kind.casefold() else "purchase",{"fn":after(lines,"№ ФН:"),"fd":after(lines,"№ ФД:"),"fpd":after(lines,"ФП")},after(lines,"ИТОГО:"),rows)

def parse_ofd_long(lines):
    provider="ofd"
    kind_i=next((i for i,x in enumerate(lines[:20]) if re.fullmatch(r"Кассовый чек\s*/\s*(?:Приход|Возврат прихода)",x,re.I)),None)
    if kind_i is None or kind_i+1>=len(lines):
        return {"source":provider,"detail_status":"store_not_supported"}
    seller=lines[kind_i+1]
    is_lenta=bool(re.fullmatch(r'ООО\s+["«]Лента["»]',seller,re.I))
    is_waste=any(re.fullmatch(r'Оплата жилищно-коммунальной услуги ["«]Обращение с ТКО["»]',x,re.I) for x in lines)
    if not is_lenta and not is_waste:
        return {"source":provider,"detail_status":"store_not_supported"}
    stamp=re.fullmatch(r"(\d{2}\.\d{2}\.\d{2,4})\s+(\d{2}:\d{2}(?::\d{2})?)",after(lines,"ДАТА ВЫДАЧИ") or "")
    if not stamp:return {"source":provider,"detail_status":"incomplete_fiscal_data"}
    try:date=dt.datetime.strptime(stamp[1],"%d.%m.%y" if len(stamp[1])==8 else "%d.%m.%Y").date().isoformat()
    except ValueError:return {"source":provider,"detail_status":"invalid_fiscal_data"}
    try:
        start=lines.index("ИТОГ");fd_i=lines.index("Номер ФД:")+1
        fd=lines[fd_i+1] if lines[fd_i]=="#" else lines[fd_i].lstrip("#")
    except (ValueError,IndexError):return {"source":provider,"detail_status":"incomplete_fiscal_data"}
    def inline(label):
        m=next((m for x in lines[:start] if (m:=re.fullmatch(label+r"\s+(\d+)",x,re.I))),None)
        return m[1] if m else None
    pattern=r"(\d+(?:[.,]\d+)?)\s+[Xx×]\s+([\d.,]+)"
    indexes=[i for i,x in enumerate(lines[:start]) if re.fullmatch(pattern,x)]
    rows=[]
    for j,i in enumerate(indexes):
        m=re.fullmatch(pattern,lines[i]);tail=lines[i+1:indexes[j+1]-1 if j+1<len(indexes) else start]
        value=next((x.removeprefix("=").strip() for x in tail if re.fullmatch(r"=\s*[\d.,]+",x)),None)
        unit=after(tail,"Мера кол-ва предмета расчета")
        if i==0 or not value or not unit:return {"source":provider,"detail_status":"item_parse_error"}
        rows.append({"name":lines[i-1],"quantity":decimal_string(m[1]),"unit":unit,"unit_price":m[2],"line_total":value})
    if len(rows)!=lines[:start].count("ПРИЗНАК ПРЕДМЕТА РАСЧЕТА"):
        return {"source":provider,"detail_status":"item_parse_error"}
    if is_lenta:store="Лента"
    else:
        if not all(re.fullmatch(r'Оплата жилищно-коммунальной услуги ["«]Обращение с ТКО["»]|Пени',r["name"],re.I) for r in rows):
            return {"source":provider,"detail_status":"mixed_utility_receipt"}
        store="Вывоз мусора"
    return verified_receipt(provider,store,seller,date,stamp[2],"return" if "возврат" in lines[kind_i].casefold() else "purchase",{"fn":inline("ФН"),"fd":fd,"fpd":inline("ФПД")},after(lines,"ИТОГ"),rows)


def parse_ofd(lines):
    provider="ofd"
    seller=after(lines,"у")
    if seller and re.fullmatch(r"ООО\s+[\"«]О[’']КЕЙ[\"»]",seller,re.I):
        store="О’КЕЙ"
    elif seller and re.fullmatch(r'ООО\s+["«]Лента["»]',seller,re.I):
        store="Лента"
    else:
        return parse_ofd_long(lines)
    stamp=after(lines,"Время")
    m=re.fullmatch(r"(\d{1,2})\s+([А-Яа-яЁё]+)\s+(\d{4}),\s+(\d{2}:\d{2}(?::\d{2})?)",stamp or "")
    if not m or m[2].casefold() not in RUS_MONTHS:
        return {"source":provider,"detail_status":"incomplete_fiscal_data"}
    try: date=dt.date(int(m[3]),RUS_MONTHS[m[2].casefold()],int(m[1])).isoformat()
    except ValueError: return {"source":provider,"detail_status":"invalid_fiscal_data"}
    # Extract the headline total separately from payment and product lines.
    total=None; kind=None
    for i,line in enumerate(lines[:20]):
        if line in ("Покупка","Возврат покупки"):
            kind="purchase" if line=="Покупка" else "return"
            if i+1<len(lines) and lines[i+1].endswith(" на"):
                pieces=[]
                for piece in lines[i+2:i+7]:
                    pieces.append(piece)
                    if "₽" in piece: break
                try: total=money_value("".join(pieces))
                except ValueError: pass
            break
    if not kind or total is None: return {"source":provider,"detail_status":"incomplete_fiscal_data"}
    expected_count=next((int(x.split()[0]) for x in lines if re.fullmatch(r"\d+\s+позиц(?:ия|ии|ий)",x,re.I)),None)
    rows=[]
    for i,line in enumerate(lines):
        if re.fullmatch(r"\d+\.",line) and i+3<len(lines):
            match=re.fullmatch(r"(\d+(?:[.,]\d+)?)\s+(.+?)\s*×\s*([\d.,]+)\s*₽",lines[i+2])
            if not match: continue
            rows.append({"name":lines[i+1],"quantity":decimal_string(match[1]),"unit":match[2],"unit_price":match[3],"line_total":lines[i+3]})
    if expected_count is None or len(rows)!=expected_count:
        return {"source":provider,"detail_status":"item_parse_error"}
    return verified_receipt(provider,store,seller,date,m[4],kind,{"fn":after(lines,"ФН"),"fd":after(lines,"ФД"),"fpd":after(lines,"ФПД")},total,rows)

def parse_services(raw_lines, provider):
    # Only the named service vendors and explicit fiscal payment formats are included.
    lines=[" ".join(line.split()) for line in raw_lines]
    def failure(status="unsupported_format"):
        return {"source":provider,"detail_status":status}
    def exact(pattern):
        return next((m for line in lines if (m:=re.fullmatch(pattern,line,re.I))),None)
    def tagged(pattern):
        m=exact(pattern+r"\s+(\d+)")
        return m[1] if m else None
    def paid(total, marker):
        try:return money_value(total)==money_value(after(lines,marker))
        except (ValueError,TypeError):return False
    def row(name, qty, price, amount, unit="услуга"):
        return {"name":name,"quantity":decimal_string(qty),"unit":unit,"unit_price":price,"line_total":amount}
    seller=next((x for x in lines[:30] if re.match(r'ООО |ПАО |Общество с ограниченной ответственностью ',x,re.I)),None)
    if not seller:return failure()
    items=[]
    if provider=="yandex_ofd":
        stores={'ооо "яндекс плюс"':"Яндекс Плюс",'ооо "яндекс.еда"':"Яндекс Еда"}
        store=stores.get(seller.casefold())
        if not store:return failure("store_not_supported")
        kind=exact(r"Кассовый чек\s*/\s*(приход|возврат прихода)")
        stamp=exact(r"(\d{1,2})\s+([а-яё]{3})\s+(\d{4})")
        months="янв фев мар апр май июн июл авг сен окт ноя дек".split()
        if not stamp or stamp[2].casefold() not in months or not kind:return failure("incomplete_fiscal_data")
        try:date=dt.date(int(stamp[3]),months.index(stamp[2].casefold())+1,int(stamp[1])).isoformat()
        except ValueError:return failure("invalid_fiscal_data")
        time=lines[lines.index(stamp[0])+1]
        total=after(lines,"Итого")
        if not paid(total,"Безналичными"):return failure("payment_not_confirmed")
        for i,line in enumerate(lines):
            # Two observed variants: price and multiplier on one line, or two lines.
            m=re.fullmatch(r"([\d.,]+)\s*₽\s*×\s*([\d.,]+)\s*=",line)
            if m and i>=1 and i+2<len(lines):
                unit=re.sub(r"^[\d.,]+\s+","",lines[i+2])
                items.append(row(lines[i-1],m[2],m[1],lines[i+1],unit))
            elif (m:=re.fullmatch(r"×\s*([\d.,]+)\s*=",line)) and i>=2 and i+1<len(lines):
                items.append(row(lines[i-2],m[1],lines[i-1],lines[i+1]))
        fiscal={"fn":after(lines,"Серийный номер ФН"),"fd":after(lines,"Номер ФД"),"fpd":after(lines,"ФПД")}
        kind="return" if "возврат" in kind[1].casefold() else "purchase"
    elif provider=="first_ofd" and seller.casefold()=='пао "ростелеком"':
        store="Ростелеком"
        stamp=exact(r"(\d{2}\.\d{2}\.\d{4})\s+(\d{2}:\d{2}(?::\d{2})?)")
        kind=exact(r"(Приход|Возврат прихода)")
        if not stamp or not kind:return failure("incomplete_fiscal_data")
        try:date=dt.datetime.strptime(stamp[1],"%d.%m.%Y").date().isoformat()
        except ValueError:return failure("invalid_fiscal_data")
        time=stamp[2]
        total=after(lines,"ИТОГО:")
        if not paid(total,"Безналичными"):return failure("payment_not_confirmed")
        for i,line in enumerate(lines):
            if re.fullmatch(r"\d+\.",line) and i+4<len(lines) and re.match(r"^(Аванс за услуги связи|Услуги связи)",lines[i+1],re.I):
                items.append(row("Аванс за услуги связи" if lines[i+1].startswith("Аванс") else "Услуги связи",lines[i+3],lines[i+2],lines[i+4]))
        fiscal={"fn":tagged(r"№ ФН:"),"fd":tagged(r"№ ФД:"),"fpd":tagged(r"ФПД:")}
        kind="return" if "возврат" in kind[1].casefold() else "purchase"
    elif provider in {"saby","odata"} and (gas_seller:=re.search(r'ГАЗПРОМ МЕЖРЕГИОНГАЗ(?:\s+([^"»]+))?',seller,re.I)):
        region=(gas_seller[1] or "").strip().title()
        store="Газпром межрегионгаз"+(" "+region if region else "")
        stamp=exact(r"(\d{2}\.\d{2}\.\d{2,4})\s+(\d{2}:\d{2}(?::\d{2})?)")
        kind=exact(r"(Приход|Возврат прихода)")
        if not stamp or not kind:return failure("incomplete_fiscal_data")
        try:date=dt.datetime.strptime(stamp[1],"%d.%m.%y" if len(stamp[1])==8 else "%d.%m.%Y").date().isoformat()
        except ValueError:return failure("invalid_fiscal_data")
        time=stamp[2]
        def label(name):
            return next((x for x in lines if x.casefold().rstrip(":")==name.casefold()),None)
        total=(after(lines,label("ИТОГО")) or "").removeprefix("=").strip()
        tender=label("БЕЗНАЛИЧНЫМИ")
        if not tender or not paid(total,tender):return failure("payment_not_confirmed")
        for i,line in enumerate(lines):
            m=re.fullmatch(r"([\d.,]+)\s*[x×]\s*([\d.,]+)",line)
            if m and i>=1 and i+1<len(lines) and any("Газоснабжение природным газом" in x for x in lines[max(0,i-2):i]):
                items.append(row("Газоснабжение природным газом",m[2],m[1],lines[i+1]))
            elif provider=="odata" and re.fullmatch(r"\d+\.",line) and i+4<len(lines):
                name=lines[i+1]
                if name.startswith("Газоснабжение природным газом"):
                    clean_name="Газоснабжение природным газом"
                elif name.startswith("Пеня за газ"):
                    clean_name="Пеня за газ"
                else:
                    return failure("item_parse_error")
                price=lines[i+2].replace(",",".")
                if not re.fullmatch(r"\d+(?:\.\d{1,2})?",price):
                    return failure("item_parse_error")
                items.append(row(clean_name,lines[i+3],format(Decimal(price),".2f"),lines[i+4]))
        fiscal=({"fn":tagged(r"ФН"),"fd":tagged(r"ФД"),"fpd":tagged(r"ФП")} if provider=="saby" else {"fn":tagged(r"№ ФН"),"fd":tagged(r"№ ФД"),"fpd":tagged(r"ФПД")})
        kind="return" if "возврат" in kind[1].casefold() else "purchase"
    else:return failure()
    return verified_receipt(provider,store,seller,date,time,kind,fiscal,total,items)

def receipt_status(lines, provider):
    # No raw message bodies, URLs, credentials, buyer address, phone or email are returned.
    # User's accounting scope excludes fuel stations and gaming purchases.
    if any(re.search(r'ЛУКОЙЛ-Югнефтепродукт|ЛЕСТА ГЕЙМС ЭДЖЕНСИ|ДИДЖИМАНИЯ',x,re.I)
           for x in lines[:50] if re.match(r'^(?:ООО|АО|ПАО|Общество с ограниченной ответственностью)\s',x,re.I)):
        return {"source":provider,"detail_status":"out_of_scope"}
    if provider == "taxcom":
        return parse_taxcom(lines)
    if provider == "ofd":
        return parse_ofd(lines)
    if provider == "lenta_copy":
        return {"source": provider, "detail_status": "notification_only"}
    if provider in {"utility_bill","telecom_bill"}:
        return {"source":provider,"detail_status":"bill_not_payment"}
    if provider in {"yandex_ofd", "first_ofd", "saby", "odata"}:
        return parse_services(lines,provider)
    if provider == "ozon":
        return {"source": provider, "detail_status": "link_only" if any("Скачать чек" in s for s in lines) else "unrecognized"}
    if provider not in {"beeline", "magnit"}:
        return {"source": provider, "detail_status": "unsupported_format"}
    try:
        marker = lines.index("КАССОВЫЙ ЧЕК")
    except ValueError:
        return {"source": provider, "detail_status": "unrecognized"}
    kind = lines[marker + 1] if marker + 1 < len(lines) else ""
    if kind.casefold() == "приход":
        kind = "purchase"
    elif "возврат" in kind.casefold():
        kind = "return"
    else:
        return {"source": provider, "detail_status": "unsupported_transaction_type"}
    items = []
    date = time = seller = total = None
    if provider == "beeline":
        seller = next((s for s in lines[:marker] if re.search(r"АГРОТОРГ|ПЕРЕКР[ЕЁ]СТОК", s, re.I) and not re.search(r"Дата|Место расчетов", s)), None)
        if not seller:
            # Some fiscal copies omit the legal entity but explicitly label the
            # point of sale. Do not invent a legal seller; verify the exact shop.
            place=after(lines[:marker],"Место расчетов") or ""
            if re.search(r"\bПят[ёе]рочка\b",place,re.I) and not any(re.match(r"^(?:ООО|ИП|АО|ПАО)\s",x,re.I) for x in lines[:marker]):
                seller="Не указан"
                store="Пятёрочка"
            else:
                return {"source": provider, "detail_status": "store_not_supported"}
        else:
            store = "Пятёрочка" if "агроторг" in seller.casefold() else "Перекрёсток"
        for i, line in enumerate(lines[:marker]):
            if DATE.fullmatch(line) and i + 1 < len(lines):
                date, time = line, lines[i + 1]
                break
            match = re.fullmatch(r"(\d{2}\.\d{2}\.\d{4})\s*\|\s*(\d{2}:\d{2}(?::\d{2})?)", line)
            if match:
                date, time = match.groups()
                break
        total = after(lines, "Итог")
        fiscal = {"fn": after(lines, "ФН"), "fd": after(lines, "ФД"), "fpd": after(lines, "ФПД")}
        for i, line in enumerate(lines):
            if line == "Цена * Кол" and 0 < i < len(lines) - 1:
                match = re.fullmatch(r"([\d.,]+)\s*\*\s*([\d.,]+)\s+(.+?)\s*=\s*([\d.,]+)", lines[i + 1])
                if not match:
                    return {"source": provider, "detail_status": "item_parse_error"}
                price, quantity, unit, value = match.groups()
                items.append({"name": lines[i - 1], "quantity": decimal_string(quantity), "unit": unit, "unit_price": decimal_string(price), "line_total": decimal_string(value)})
    else:
        seller = next((s for s in lines[:marker + 5] if "тандер" in s.casefold()), None)
        if not seller:
            return {"source": provider, "detail_status": "store_not_supported"}
        store = "Магнит"
        for line in lines:
            match = re.fullmatch(r"(\d{2}\.\d{2}\.\d{4})\s+(\d{2}:\d{2}(?::\d{2})?)", line)
            if match:
                date, time = match.groups()
                break
        total = after(lines, "ИТОГО:")
        fiscal = {"fn": after(lines, "N ФН:"), "fd": after(lines, "N ФД:"), "fpd": after(lines, "ФП")}
        try:
            first, last = lines.index("СУММА ПР.") + 1, lines.index("ИТОГО:")
        except ValueError:
            return {"source": provider, "detail_status": "item_parse_error"}
        indexes = [i for i in range(first, last - 2) if NUMBER.fullmatch(lines[i]) and MONEY.fullmatch(lines[i + 1]) and MONEY.fullmatch(lines[i + 2])]
        for j, i in enumerate(indexes):
            tail = lines[i + 3:indexes[j + 1] if j + 1 < len(indexes) else last]
            items.append({"name": lines[i - 1], "quantity": decimal_string(lines[i]), "unit": after(tail, "МЕРА КОЛИЧЕСТВА ПР. РАСЧЕТА"), "unit_price": decimal_string(lines[i + 1]), "line_total": decimal_string(lines[i + 2])})
        if lines.count("ПРИЗНАК ПР. РАСЧЕТА") != len(items):
            return {"source": provider, "detail_status": "item_parse_error"}
    if not (date and time and re.fullmatch(r"\d{2}:\d{2}(?::\d{2})?", time) and total and MONEY.fullmatch(total) and items and all(re.fullmatch(r"\d+", v or "") for v in fiscal.values())):
        return {"source": provider, "detail_status": "incomplete_fiscal_data"}
    try:
        date = dt.datetime.strptime(date, "%d.%m.%Y").date().isoformat()
        if not all(NUMBER.fullmatch(item["quantity"] or "") and MONEY.fullmatch(item["unit_price"] or "") and MONEY.fullmatch(item["line_total"] or "") for item in items):
            raise ValueError("invalid line values")
        item_total = sum(Decimal(item["line_total"]) for item in items)
        total = decimal_string(total)
        if item_total != Decimal(total):
            return {"source": provider, "detail_status": "sum_mismatch"}
    except (ValueError, ArithmeticError):
        return {"source": provider, "detail_status": "invalid_fiscal_data"}
    for i, item in enumerate(items, start=1):
        item["line_number"] = i
    return {"source": provider, "detail_status": "complete", "store": store, "seller": seller, "receipt_date_local": date, "receipt_time_local": time, "currency": "RUB", "type": kind, "fiscal": fiscal, "total": total, "items_sum": str(item_total), "items": items}

def config(mail_source="yandex"):
    # Separate local credential files; nothing can be supplied by MCP callers.
    yandex_path = Path(os.environ.get("YANDEX_RECEIPTS_CREDENTIALS", ROOT / "credentials.json"))
    if mail_source=="yandex":
        path=yandex_path
    elif mail_source=="gmail":
        path=Path(os.environ.get("GMAIL_RECEIPTS_CREDENTIALS",yandex_path.with_name("gmail-credentials.json")))
    else:
        raise ValueError("Unsupported mailbox")
    with path.open(encoding="utf-8") as file:
        data=json.load(file)
    if not data.get("email") or not data.get("app_password"):
        raise ValueError("Mailbox credentials not configured")
    return data

@contextmanager
def mailbox(mail_source="yandex"):
    c=None
    try:
        creds=config(mail_source)
        if mail_source=="gmail":
            host="imap.gmail.com"
            folder=creds.get("mailbox")
            if not isinstance(folder,str) or not re.fullmatch(r'"[^"\r\n]+"|[A-Za-z0-9._/-]+',folder):
                raise ValueError("Gmail All Mail folder not configured")
        else:
            host="imap.yandex.ru";folder="INBOX"
        c=imaplib.IMAP4_SSL(host,993,ssl_context=ssl.create_default_context(),timeout=20)
        c.login(creds["email"],creds["app_password"])
        status,_=c.select(folder,readonly=True)
        if status!="OK":raise RuntimeError("Read-only mailbox selection failed")
        yield c
    except (FileNotFoundError,PermissionError,OSError,imaplib.IMAP4.error,ValueError):
        # Do not echo server responses or credentials in tool errors.
        raise RuntimeError(f"Read-only {mail_source} IMAP connection unavailable; check local credentials and IMAP permissions") from None
    finally:
        if c is not None:
            try:c.logout()
            except Exception:pass

def sender_query():
    # IMAP prefix OR: OR FROM a OR FROM b FROM c, one round trip.
    senders=list(SOURCES)
    args=[]
    for sender in senders[:-1]:args.extend(("OR","FROM",sender))
    args.extend(("FROM",senders[-1]))
    return args

def candidate_uids(c,*filters):
    # Both servers support standard FROM/OR search; exact sender still checked below.
    status,data=c.uid("SEARCH",None,*filters,*sender_query())
    if status!="OK":raise RuntimeError("IMAP search failed")
    return {int(i) for i in (data[0] or b"").split() if i.isdigit()} if data else set()

def imap_date(value):
    return f"{value.day:02d}-{MONTHS[value.month - 1]}-{value.year:04d}"

def bounded_dates(start_date, end_date):
    a, b = dt.date.fromisoformat(start_date), dt.date.fromisoformat(end_date)
    if b < a or (b-a).days > 365 or b > dt.date.today():
        raise ValueError("Use an inclusive date range of at most 366 days, not in the future")
    return imap_date(a), imap_date(b + dt.timedelta(days=1))

def fetch_bytes(c, uid, section):
    status, data = c.uid("FETCH", str(uid), section)
    if status != "OK":
        return None
    return next((entry[1] for entry in data if isinstance(entry, tuple) and isinstance(entry[1], bytes)), None)

@MCP.tool(annotations=READ_ONLY)
def search_receipts(start_date: str, end_date: str, limit: int = 10, offset: int = 0, include_items: bool = True) -> dict:
    """Read-only receipt search in Yandex INBOX. Fixed fiscal senders only, no arbitrary mail or links. Use pagination, deduct duplicate fiscal IDs across pages."""
    return search_mail_receipts("yandex",start_date,end_date,limit,offset,include_items)

@MCP.tool(annotations=READ_ONLY)
def search_gmail_receipts(start_date: str, end_date: str, limit: int = 5, offset: int = 0, include_items: bool = True) -> dict:
    """Read-only receipt search in personal Gmail All Mail (incl. archived, not Spam/Trash). Fixed fiscal senders only. Dates YYYY-MM-DD inclusive. Deduct duplicate fiscal IDs across pages and both mailboxes."""
    return search_mail_receipts("gmail",start_date,end_date,limit,offset,include_items)

def search_mail_receipts(mail_source,start_date,end_date,limit,offset,include_items):
    since, before = bounded_dates(start_date, end_date)
    if not 1 <= limit <= 20 or offset < 0:
        raise ValueError("limit 1–20; offset >= 0")
    result = []
    with (mailbox() if mail_source=="yandex" else mailbox("gmail")) as c:
        matches=sorted(candidate_uids(c,"SINCE",since,"BEFORE",before),reverse=True)
        complete_keys = set()
        for uid in matches[offset:offset+limit]:
            # Match the exact parsed sender before fetching any raw body.
            raw_header = fetch_bytes(c, uid, "(BODY.PEEK[HEADER.FIELDS (FROM)])")
            if not raw_header:
                result.append({"uid": uid, "detail_status": "header_unavailable"})
                continue
            header = BytesParser(policy=policy.default).parsebytes(raw_header)
            sender = parseaddr(str(header.get("From", "")))[1].casefold()
            provider = SOURCES.get(sender)
            if not provider:
                result.append({"uid": uid, "detail_status": "sender_not_allowlisted"})
                continue
            status, size_data = c.uid("FETCH", str(uid), "(RFC822.SIZE)")
            size = re.search(rb"RFC822\.SIZE\s+(\d+)", b" ".join(v for v in size_data or [] if isinstance(v, bytes))) if status == "OK" else None
            if not size or int(size[1]) > LIMIT_BYTES:
                result.append({"uid": uid, "source": provider, "detail_status": "message_size_unavailable_or_too_large"})
                continue
            raw = fetch_bytes(c, uid, "(BODY.PEEK[])")
            if not raw or len(raw)>LIMIT_BYTES:
                result.append({"uid": uid, "source": provider, "detail_status": "body_unavailable"})
                continue
            mail = BytesParser(policy=policy.default).parsebytes(raw)
            if parseaddr(str(mail.get("From", "")))[1].casefold() != sender:
                result.append({"uid": uid, "detail_status": "sender_mismatch"})
                continue
            item = receipt_status(body_lines(mail), provider)
            item["uid"] = uid
            if item.get("detail_status") == "complete":
                key = tuple(item["fiscal"].values())
                if key in complete_keys:
                    item = {"uid": uid, "source": provider, "detail_status": "duplicate_fiscal_id", "fiscal": item["fiscal"]}
                else:
                    complete_keys.add(key)
                    item["item_count"] = len(item["items"])
                    if not include_items:
                        del item["items"]
            result.append(item)
    return {"mail_source":mail_source, "mailbox": "INBOX" if mail_source=="yandex" else "All Mail", "date_basis": "IMAP message receipt date; receipt local date may differ", "candidate_count": len(matches), "offset": offset, "next_offset": offset + limit if offset + limit < len(matches) else None, "records": result, "source_allowlist": list(SOURCES)}

if __name__ == "__main__":
    MCP.run(transport="stdio")
