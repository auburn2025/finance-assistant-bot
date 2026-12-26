"""Synthetic source DB; no personal transactions, real fiscal IDs or secrets."""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import analytics
import categories
import snapshot

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def row(name, amount, unit="шт.",quantity="1"):
    return {"name":name,"quantity":quantity,"unit":unit,"unit_price":amount,"line_total":amount}


def source_fixture(path,meters=False):
    with closing(sqlite3.connect(path)) as c, c:
        c.executescript("""
          CREATE TABLE app_meta(key TEXT,value TEXT);
          INSERT INTO app_meta VALUES('schema_version','9');
          CREATE TABLE categories(id INTEGER,name TEXT,is_active INTEGER);
          INSERT INTO categories VALUES(1,'Продукты',1),(2,'Газ отдельно',1),(3,'Коммунальные услуги: свет, вода, мусор',1),(4,'Вода и водоотведение',1);
          CREATE TABLE transactions(id INTEGER,type TEXT,amount REAL,category_id INTEGER,operation_date TEXT,import_id INTEGER,comment TEXT);
          INSERT INTO transactions VALUES(1,'expense',100.00,1,'10.01.2026',1,'Bank secret@example.invalid');
          INSERT INTO transactions VALUES(2,'expense',200.00,1,'10.01.2026',NULL,'Чек');
          INSERT INTO transactions VALUES(3,'expense',300.00,2,'11.01.2026',NULL,'Чек');
          INSERT INTO transactions VALUES(4,'expense',400.00,3,'12.01.2026',1,'ЖКУ ЛС 123456789012');
          INSERT INTO transactions VALUES(5,'income',1000.00,1,'05.01.2026',1,'salary');
          CREATE TABLE statement_imports(id INTEGER,statement_type TEXT,file_name TEXT);
          INSERT INTO statement_imports VALUES(1,'bank','private.pdf');
          CREATE TABLE receipt_records(id INTEGER,store TEXT,receipt_date TEXT,receipt_time TEXT,total_kopecks INTEGER,receipt_type TEXT,payload TEXT,status TEXT,transaction_id INTEGER,fn TEXT,fd TEXT,fpd TEXT);
          CREATE TABLE regular_payments(id INTEGER,title TEXT,day_of_month INTEGER,amount REAL,category_id INTEGER,is_active INTEGER,last_paid_at TEXT);
          INSERT INTO regular_payments VALUES(1,'Передать показания: газ',20,NULL,2,1,NULL);
          CREATE TABLE budget_limits(id INTEGER,category_id INTEGER,monthly_limit REAL,is_active INTEGER);
          INSERT INTO budget_limits VALUES(1,1,1000,1);
        """)
        def rec(i,store,day,total,items,status,tid,paid=True,**kw):
            printed=sum(analytics.exact_cents(x["line_total"]) for x in items)
            p={"items":items,"total":analytics.rub(total),"items_sum":analytics.rub(printed),"payment_confirmed":paid,"fiscal":{"fn":"fictional"},"mail_source":"gmail",**kw}
            c.execute("INSERT INTO receipt_records VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",(i,store,day,"10:00",total,"purchase",json.dumps(p),status,tid,"fake","fake","fake"))
        # Advance on Jan 10, itemized final settlement on Jan 11.
        rec(1,"Магнит","2026-01-10",10000,[row("Платеж","100.00")],"matched",1)
        rec(2,"Магнит","2026-01-11",10000,[row("Молоко","60.00"),row("Хлеб","40.00")],"settlement",1,False,payment_basis="advance_settlement",settlement_of_receipt_id=1)
        # Exact paid amount 200.00, printed item sum 200.50; reviewed cash adjustment.
        rec(3,"Пятёрочка","2026-01-10",20000,[row("Сигареты","150.00"),row("Яблоки","50.50")],"imported",2,True,adjustment_reason="user_reviewed_cash_fiscal_total_difference",payment_method="cash",unallocated_difference_kopecks=-50)
        rec(4,"Газпром межрегионгаз","2026-01-11",30000,[row("Газоснабжение природным газом","295.00"),row("Пеня за газ","5.00")],"imported",3)
        rec(5,"Магнит","2026-01-11",10000,[row("Чек на проверке","100.00")],"review",None)
        if meters:
            c.execute("CREATE TABLE meter_readings(id INTEGER,utility TEXT,reading_date TEXT,value TEXT,unit TEXT,meter_key TEXT)")
            c.execute("INSERT INTO meter_readings VALUES(1,'gas','2026-01-10','12.345','m3','main')")
            c.execute("INSERT INTO meter_readings VALUES(2,'water','2026-01-11','6.7','m3','cold')")


class FinanceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.source=self.root/"source.db";self.out=self.root/"snapshot.db"
        source_fixture(self.source)
        snapshot.export_snapshot(self.source,self.out)

    def test_snapshot_minimal_and_readonly(self):
        with closing(analytics.connect(self.out)) as c:
            cols={r[1] for r in c.execute("PRAGMA table_info(transactions)")}
            self.assertNotIn("comment",cols)
            cols={r[1] for r in c.execute("PRAGMA table_info(receipt_records)")}
            self.assertNotIn("fn",cols)
            self.assertNotIn("fiscal",c.execute("SELECT payload FROM receipt_records WHERE id=1").fetchone()[0])
            self.assertEqual(c.execute("PRAGMA query_only").fetchone()[0],1)
            with self.assertRaises(sqlite3.OperationalError):c.execute("DELETE FROM transactions")
        self.assertEqual(self.out.stat().st_mode & 0o777,0o600)

    def test_ledger_and_receipt_reconciliation(self):
        with closing(analytics.connect(self.out)) as c:
            r=analytics.expense_summary(c,"2026-01-01","2026-01-31")
            self.assertEqual(r["recorded_expenses_rub"],"1000.00")
            self.assertEqual(r["recorded_income_rub"],"1000.00")
            self.assertEqual(r["detail_coverage"]["expense_count_without_receipts"],1)
            a=r["receipt_reconciliation"]
            self.assertEqual((a["effective_receipts"],a["item_rows"],a["excluded_advance_receipts"]),(3,6,1))
            self.assertEqual(a["fiscal_receipt_total_rub"],"600.00")
            self.assertEqual(a["linked_ledger_total_rub"],"600.00")
            self.assertEqual(a["printed_item_total_rub"],"600.50")
            self.assertEqual(a["unallocated_reviewed_difference_rub"],"-0.50")
            self.assertEqual(a["ledger_minus_receipt_total_rub"],"0.00")
            # No advance is counted as a food purchase, even across a day boundary.
            d=analytics.item_details(c,"2026-01-10","2026-01-10")
            self.assertEqual(d["count"],2)
            self.assertEqual(analytics.item_details(c,"2026-01-11","2026-01-11")["count"],4)

    def test_classification(self):
        examples=[
            ("Чипсы LAYS Сметана и зелень","Лента","Продукты и напитки","Снеки, орехи и семечки"),
            ("Йогурт с киви","Лента","Продукты и напитки","Молочные продукты и сыры"),
            ("Сосиски с сыром","Магнит","Продукты и напитки","Колбасы и мясные деликатесы"),
            ("Майонез с перепелиным яйцом","Лента","Продукты и напитки","Масла, соусы и специи"),
            ("Нап.пив.БАЛТИКА №0","Магнит","Продукты и напитки","Безалкогольное пиво"),
            ("Пиво светлое 4%","Магнит","Алкоголь","Пиво и пивные напитки"),
            ("Корм для кошек курица","Магнит","Животные","Корм"),
            ("Табачные сигареты","Лента","Табак и вейпы","Табачные изделия и электронные устройства"),
            ("Вода питьевая 5л","Магнит","Продукты и напитки","Питьевая вода"),
            ("Оплата водоснабжения","Водоканал","Коммунальные услуги","Водоснабжение"),
            ("Пеня за газ","Газпром межрегионгаз","Коммунальные услуги","Газ — пени"),
            ("Пени","Вывоз мусора","Коммунальные услуги","ТКО — пени"),
            ("Сборка заказа","Лента","Услуги заказа","Сборка и упаковка"),
            ("Тариф Яндекс 360","Яндекс 360","Цифровые сервисы","Облачные сервисы"),
        ]
        for n,s,a,b in examples:
            with self.subTest(n=n):
                r=categories.classify(n,s);self.assertEqual((r.category,r.subcategory),(a,b))
        self.assertEqual(categories.classify("Нераспознанный SKU 9","Тест").basis,"unknown")

    def test_item_filters_and_budget(self):
        with closing(analytics.connect(self.out)) as c:
            r=analytics.item_summary(c,"2026-01-01","2026-01-31","product",query="молоко")
            self.assertEqual(r["group_count"],1)
            self.assertEqual(r["groups"][0]["quantity"],"1")
            d=analytics.item_details(c,"2026-01-01","2026-01-31",limit=2)
            self.assertEqual(d["next_offset"],2)
            b=analytics.budget_overview(c,"2026-01")
            self.assertEqual(b["limits"][0]["remaining_rub"],"700.00")
            with self.assertRaises(ValueError):analytics.item_details(c,"2026-01-01","2026-01-31",limit=101)

    def test_meter_availability_and_utility_detail(self):
        with closing(analytics.connect(self.out)) as c:
            u=analytics.utility_history(c,"2026-01-01","2026-01-31")
            self.assertFalse(u["meter_readings"]["available"])
            self.assertEqual({x["utility"] for x in u["ledger_utility_expenses"]},{"Газ","Неразделённые ЖКУ"})
            self.assertEqual({x["service"] for x in u["receipt_utility_lines"]},{"Газоснабжение","Газ — пени"})
        other=self.root/"meters-source.db";src=self.root/"meters.db";source_fixture(other,True)
        snapshot.export_snapshot(other,src)
        with closing(analytics.connect(src)) as c:
            m=analytics.meter_readings(c,"2026-01-01","2026-01-31","gas")
            self.assertEqual(m["count"],1)
            self.assertEqual(m["readings"][0]["value"],"12.345")
            self.assertEqual(m["readings"][0]["meter_key"],"main")

    def test_overfull_settlement_not_double_counted(self):
        # A second final receipt referencing the same advance cannot inflate data.
        with closing(sqlite3.connect(self.source)) as c, c:
            c.execute("INSERT INTO receipt_records SELECT 6,store,receipt_date,receipt_time,total_kopecks,receipt_type,payload,status,transaction_id,fn,fd,fpd FROM receipt_records WHERE id=2")
        snapshot.export_snapshot(self.source,self.out)
        with closing(analytics.connect(self.out)) as c:
            a=analytics.expense_summary(c,"2026-01-01","2026-01-31")["receipt_reconciliation"]
            self.assertEqual(a["invalid_records"]["settlement_exceeds_advance"],2)
            self.assertEqual(a["fiscal_receipt_total_rub"],"600.00")

    def test_mcp_handshake_and_actual_tool(self):
        async def run():
            env={**os.environ,"FINANCE_MCP_DB":str(self.out)}
            async with stdio_client(StdioServerParameters(command=sys.executable,args=["server.py"],env=env,cwd=str(Path(__file__).parent))) as (reader,writer):
                async with ClientSession(reader,writer) as session:
                    await session.initialize()
                    ts=(await session.list_tools()).tools
                    self.assertEqual(len(ts),6)
                    self.assertTrue(all(x.annotations.readOnlyHint and not x.annotations.destructiveHint for x in ts))
                    r=await session.call_tool("finance_overview",{"start_date":"2026-01-01","end_date":"2026-01-31"})
                    self.assertFalse(r.isError)
                    r=await session.call_tool("meter_readings",{"start_date":"2026-01-01","end_date":"2026-01-31"})
                    self.assertFalse(r.isError)
                    r=await session.call_tool("purchase_summary",{"start_date":"2026-02-01","end_date":"2026-01-01"})
                    self.assertTrue(r.isError)
        asyncio.run(run())


if __name__=="__main__":unittest.main()
