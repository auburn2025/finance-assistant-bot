import datetime as dt
import json
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from bot import database, receipt_importer as ri
from bot.schema_migrations import migrate_to_schema_8
from receipts import poll_yandex as poller

DAY="2026-01-02"
BANK_DAY="02.01.2026"


def receipt(fd="1",store="Лента",amount="120.00",kind="purchase",paid=True):
    return {"source":"synthetic","detail_status":"complete","store":store,"receipt_date_local":DAY,
            "receipt_time_local":"12:30","currency":"RUB","type":kind,
            "fiscal":{"fn":"1234567890123456","fd":fd,"fpd":"999999"},
            "total":amount,"items_sum":amount,"payment_confirmed":paid,
            "items":[{"name":"Тестовый товар","unit":"шт.","quantity":"1","unit_price":amount,"line_total":amount}]}


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)
        self.db=self.path/"test.db"
        self.patches=[patch.object(database,"DATA_DIR",self.path),patch.object(database,"DB_PATH",self.db)]
        for p in self.patches:p.start()
        migrate_to_schema_8()
        self.c=database.get_connection()
        self.addCleanup(self.temp.cleanup)
        for p in self.patches:self.addCleanup(p.stop)
        self.addCleanup(self.c.close)

    def expense(self,amount,comment="test",date=BANK_DAY,bank=None):
        category=self.c.execute("SELECT id FROM categories WHERE name='Продукты'").fetchone()[0]
        return self.c.execute("INSERT INTO transactions(type,amount,category_id,comment,operation_date,import_id) VALUES('expense',?,?,?,?,?)",(amount,category,comment,date,bank)).lastrowid

    def bank(self,n=1):
        self.c.execute("INSERT INTO statement_imports(id,file_name) VALUES(?,?)",(n,f"statement-{n}.pdf"))
        return n

    def total(self):
        return self.c.execute("SELECT COUNT(*),ROUND(COALESCE(SUM(amount),0),2) FROM transactions").fetchone()

    def op(self,amount,description="LENTA"):
        return SimpleNamespace(amount=amount,operation_date=BANK_DAY,description=description,category="Продукты")

    def test_inserts_exact_items_and_duplicate(self):
        a=receipt()
        self.assertEqual(ri.import_batch(self.c,[("1-1",a)]),{"imported":1})
        self.assertEqual(ri.import_batch(self.c,[("1-2",a)]),{"duplicate":1})
        self.assertEqual(ri.import_batch(self.c,[("1-1",a)]),{"already_seen":1})
        self.assertEqual(tuple(self.total()),(1,120.0))
        row=self.c.execute("SELECT * FROM receipt_records").fetchone()
        self.assertEqual(row["total_kopecks"],12000)
        self.assertEqual(json.loads(row["payload"])["items"][0]["name"],"Тестовый товар")

    def test_exact_existing_match_and_rollback(self):
        tid=self.expense(120,"Yandex | LENTA",bank=self.bank())
        self.assertEqual(ri.import_batch(self.c,[("1-1",receipt())]),{"matched":1})
        self.assertEqual(self.c.execute("SELECT transaction_id FROM receipt_records").fetchone()[0],tid)
        ri.rollback_bank_receipts(self.c,1)
        self.c.execute("DELETE FROM transactions WHERE import_id=1")
        self.assertEqual(tuple(self.total()),(1,120.0))
        self.assertIsNone(self.c.execute("SELECT import_id FROM transactions").fetchone()[0])

    def test_ambiguous_existing_and_refund(self):
        self.expense(120,"unknown")
        self.expense(120,"LENTA")
        self.assertEqual(ri.import_batch(self.c,[("1-1",receipt()),("1-2",receipt("2",kind="return")),("1-3",receipt("3",paid=False))]),{"review":3})
        self.assertEqual(tuple(self.total()),(2,240.0))
        self.assertEqual(self.c.execute("SELECT count(*) FROM receipt_records WHERE status='review'").fetchone()[0],3)

    def test_utility_categories(self):
        for i,store in enumerate(("Газпром межрегионгаз Тест","Электроэнергия","Водоканал","Вывоз мусора"),1):
            self.assertEqual(ri.import_batch(self.c,[(f"utility-{i}",receipt(str(i),store))]),{"imported":1})
        categories=[r[0] for r in self.c.execute("SELECT c.name FROM transactions t JOIN categories c ON c.id=t.category_id ORDER BY t.id")]
        self.assertEqual(categories,["Газ отдельно","Электроэнергия","Вода и водоотведение","Вывоз мусора"])
        mixed=receipt("10","Водоканал")
        mixed["items"][0]["name"]="Электроэнергия и водоснабжение"
        self.assertEqual(ri.import_batch(self.c,[("mixed",mixed)]),{"review":1})
        self.c.commit()
        self.assertEqual(database.classify_text("Газпром АЗС"),"Автомобиль / бензин")
        self.assertEqual(database.classify_text("Оплата водоснабжения Водоканал"),"Вода и водоотведение")

    def test_silent_notifications_for_link_and_excluded(self):
        results=ri.import_batch(self.c,[(x,{"detail_status":x}) for x in ("link_only","notification_only","out_of_scope","bill_not_payment")])
        self.assertEqual(sum(results.values()),4)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM receipt_events WHERE notified_at IS NULL").fetchone()[0],0)
        self.assertEqual(tuple(self.total()),(0,0))
    def test_bad_item_bill_and_conflict(self):
        bad=receipt();bad["items"][0]["line_total"]="1.00"
        out=ri.import_batch(self.c,[("bad",bad),("bill",{"detail_status":"bill_not_payment"}),("new",receipt("2")),("conflict",receipt("2",amount="121.00"))])
        self.assertEqual(out,{"review":2,"bill_not_payment":1,"imported":1})
        self.assertEqual(tuple(self.total()),(1,120.0))

    def test_later_bank_unique_and_second_bank_review(self):
        ri.import_batch(self.c,[("1-1",receipt())])
        self.assertEqual(ri.reconcile_bank(self.c,self.bank(),1,self.op(120)),"matched")
        self.assertEqual(ri.reconcile_bank(self.c,self.bank(2),1,self.op(120)),"review")
        self.assertIsNone(ri.reconcile_bank(self.c,2,2,self.op(400,"Other merchant")))
        self.assertEqual(tuple(self.total()),(1,120.0))
        ri.rollback_bank_receipts(self.c,1)
        self.assertEqual(ri.reconcile_bank(self.c,self.bank(3),1,self.op(120)),"matched")

    def test_combined_food_both_directions(self):
        food=[receipt(str(i),"Яндекс Еда",amount) for i,amount in enumerate(("100.00","20.00","10.00"),1)]
        group=[(f"event-{i}",r) for i,r in enumerate(food)]
        self.assertEqual(ri.import_batch(self.c,group),{"imported":3})
        self.assertEqual(ri.reconcile_bank(self.c,self.bank(),1,self.op(130,"YANDEX*EDA")),"matched")
        self.assertEqual(tuple(self.total()),(3,130.0))
        # New isolated receipt group matched against preexisting combined expense.
        self.c.execute("DELETE FROM receipt_records");self.c.execute("DELETE FROM receipt_events");self.c.execute("DELETE FROM transactions")
        tid=self.expense(130,"YANDEX*EDA")
        self.assertEqual(ri.import_batch(self.c,group),{"matched":3})
        self.assertEqual(self.c.execute("SELECT count(DISTINCT transaction_id) FROM receipt_records").fetchone()[0],1)
        self.assertEqual(tuple(self.total()),(1,130.0))

    def test_repeated_different_fiscal_ids_and_delete(self):
        ri.import_batch(self.c,[("e1",receipt("1")),("e2",receipt("2"))])
        self.assertEqual(tuple(self.total()),(2,240.0))
        self.c.commit()
        tid=self.c.execute("SELECT transaction_id FROM receipt_records WHERE fd='1'").fetchone()[0]
        self.assertTrue(database.delete_transaction(tid))
        self.assertEqual(ri.import_batch(self.c,[("resend",receipt("1"))]),{"duplicate":1})
        self.assertEqual(tuple(self.total()),(1,120.0))
        self.assertEqual(self.c.execute("SELECT status FROM receipt_records WHERE fd='1'").fetchone()[0],"deleted")

    def test_dry_run_spool_and_notification(self):
        spool=self.path/"spool";spool.mkdir()
        (spool/"a.json").write_text(json.dumps(receipt()))
        (spool/"bad.json").write_text("bad")
        self.assertEqual(ri.import_spool(spool,db_path=self.db,dry_run=True),{"review":1,"imported":1})
        self.assertEqual(tuple(self.total()),(0,0))
        self.assertEqual(ri.import_spool(spool,db_path=self.db),{"review":1,"imported":1})
        self.assertEqual(ri.import_spool(spool,db_path=self.db),{})
        events=ri.pending_notifications()
        self.assertEqual(len(events),2)
        ri.notified([x["event_key"] for x in events])
        self.assertEqual(ri.pending_notifications(),[])


class PollTests(unittest.TestCase):
    def test_payment_formats(self):
        for lines in (["БЕЗНАЛИЧНЫМИ:","120.00"],["120,00 ₽ безналичными"],["Наличными:","20.00","Безналичными","100.00"]):
            self.assertTrue(poller.payment_confirmed(receipt(),lines))
        self.assertFalse(poller.payment_confirmed(receipt(),["Безналичными","0.00","Предоплатой","120.00"]))
        self.assertFalse(poller.payment_confirmed(receipt(),["Наличными","120.00","Наличными","100.00"]))

    def test_checkpoint_error_and_uid_reset(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); state=root/"state.json";spool=root/"spool"
            class Fake:
                validity=1
                def response(self,name):return name,[str(self.validity if name=="UIDVALIDITY" else 4).encode()]
                def uid(self,*args): return "OK",[b"1 2 3"]
            c=Fake()
            @contextmanager
            def mailbox():yield c
            reader=SimpleNamespace(mailbox=mailbox,imap_date=lambda x:x.isoformat())
            def read(_,__,uid):
                if uid==2:raise RuntimeError("unavailable")
                return None if uid==1 else receipt(str(uid))
            with patch.object(poller,"read_uid",side_effect=read):
                with self.assertRaises(RuntimeError):poller.poll(reader,state,spool,"2026-01-01")
            self.assertEqual(json.loads(state.read_text())["last_uid"],1)
            with patch.object(poller,"read_uid",side_effect=lambda r,c,uid:receipt(str(uid))) as mock:
                self.assertEqual(poller.poll(reader,state,spool)["queued"],2)
                self.assertEqual([x.args[2] for x in mock.call_args_list],[2,3])
                self.assertEqual(poller.poll(reader,state,spool)["queued"],0)
                c.validity=2
                self.assertEqual(poller.poll(reader,state,spool)["queued"],3)
            self.assertEqual(len(list(spool.glob("*.json"))),5)

    def test_independent_mailbox_cursors_and_shared_fiscal_dedup(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);spool=root/"spool"
            class Fake:
                def response(self,name):return name,[b"10" if name=="UIDVALIDITY" else b"2"]
            opened=[]
            @contextmanager
            def mailbox(source="yandex"):
                opened.append(source)
                yield Fake()
            reader=SimpleNamespace(mailbox=mailbox,imap_date=lambda x:x.isoformat(),candidate_uids=lambda c,*q:{1})
            with patch.object(poller,"read_uid",side_effect=lambda r,c,uid:receipt("321")):
                poller.poll(reader,root/"yandex"/"state.json",spool,"2026-01-01",mail_source="yandex")
                poller.poll(reader,root/"gmail"/"state.json",spool,"2026-01-01",mail_source="gmail")
            self.assertEqual(opened,["yandex","gmail"])
            self.assertEqual(sorted(p.name for p in spool.glob("*.json")),["gmail-10-1.json","yandex-10-1.json"])
            records=ri.load_spool(spool)
            self.assertEqual({value["mail_source"] for _,value in records},{"gmail","yandex"})
            with sqlite3.connect(":memory:") as c:
                c.row_factory=sqlite3.Row
                c.execute("CREATE TABLE categories(id INTEGER PRIMARY KEY,name TEXT UNIQUE,is_active INTEGER DEFAULT 1)")
                c.execute("INSERT INTO categories(name) VALUES ('Продукты')")
                c.execute("CREATE TABLE transactions(id INTEGER PRIMARY KEY,type TEXT,amount REAL,category_id INTEGER,comment TEXT,operation_date TEXT,import_id INTEGER)")
                ri.migrate_receipts(c)
                self.assertEqual(ri.import_batch(c,records),{"duplicate":1,"imported":1})
                self.assertEqual(c.execute("SELECT COUNT(*) FROM transactions").fetchone()[0],1)
            with self.assertRaises(RuntimeError):
                poller.poll(reader,root/"yandex"/"state.json",spool,mail_source="gmail")

if __name__=="__main__":unittest.main()
