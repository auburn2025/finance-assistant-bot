"""Synthetic fixture suite. No personal identifiers, real bills or mailbox contents."""
from contextlib import closing
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import patch
import tempfile
import unittest

from bot import database
from bot.schema_migrations import migrate_to_schema_10
from bot import utility_importer as ui
from receipts import utility_parser as parser
from finance_mcp import analytics, snapshot

SALT=b"test-only-utility-key"
EIRC="""Платежный документ за февраль 2026г.
Дата последней оплаты ЭЭ:  10.02.2026
Сумма последней оплаты ЭЭ:  100,00 р.
Всего к оплате:  120,00 р.
Итого к оплате с учетом пени:  122,00 р.
Электроснабжение Лицевой счет: 1111111111
ПАО "Астраханская энергосбытовая компания"
в банке;   20,00    120,00    2,00
Информация о начислениях
Электроснабжение  кВт.ч  53  10(2)  10.00  100,00  100,00
*Указывается объем
Справочная информация о ИПУ
ЭЭ  ДомКвартира  999777555  01.01.2036  14.02.2026  500 (1)
"""
RT="""Счет за февраль 2026
Лицевой счет: 2222222222
Дата формирования счета: 05.03.2026
Оплатить до: 20.03.2026
К оплате:  300 руб. 00 коп.
РАСЧЕТЫ ЗА ФЕВРАЛЬ 2026
Итого  -100.00  500.00  300.00  -300.00
Подробнее о начислениях
"""
GAS="""Информация о передаче показаний
Лицевой счет
1111111111
Поставщик услуг
Межрегионгаз Астрахань
Серийный номер
777555999
Предыдущие показания
1000
Текущие показания
1025
Расход
25
Дата операции
22.02.2026 12:41
"""


def mail(sender,subject,text,date="Sun, 22 Feb 2026 12:41:00 +0300"):
    m=EmailMessage();m["From"]=sender;m["Subject"]=subject;m["Date"]=date;m.set_content(text)
    return m


def gas():
    return parser.parse_message(mail("no-reply@abr-region.ru","Информация о передаче показаний",GAS),SALT,None)


def eirc():
    bs,rs=parser.astrc_bills(EIRC,"2026-02","2026-03-01",SALT)
    return {"source":"astrc","status":"complete","bills":bs,"readings":rs}


class ParserTests(unittest.TestCase):
    def test_bill_and_meter(self):
        r=eirc()
        b=r["bills"][0];m=r["readings"][0]
        self.assertEqual((b["charged_kopecks"],b["due_kopecks"],b["penalty_kopecks"]),(10000,12000,200))
        self.assertEqual((b["last_payment_date"],b["last_payment_kopecks"]),("2026-02-10",10000))
        self.assertEqual((m["reading_date"],m["value"]),("2026-02-14","500"))
        self.assertEqual(b["volume_basis"],"meter")
        self.assertNotIn("1111111111",str(r));self.assertNotIn("999777555",str(r))
        self.assertEqual(parser.astrc_bills(EIRC.replace("10(2)","10(3)"),"2026-02","2026-03-01",SALT)[0][0]["volume_basis"],"average")
        with self.assertRaises(ValueError):parser.astrc_bills(EIRC.replace("122,00","122,01"),"2026-02","2026-03-01",SALT)
        with self.assertRaises(ValueError):parser.astrc_bills(EIRC,"2026-01","2026-03-01",SALT)

    def test_rt_signed_balance(self):
        r=parser.rostelecom_bill(RT,"2026-02","2026-03-03",SALT)
        self.assertEqual((r["opening_debt_kopecks"],r["charged_kopecks"],r["paid_kopecks"],r["closing_debt_kopecks"]),(10000,50000,30000,30000))
        with self.assertRaises(ValueError):parser.rostelecom_bill(RT.replace("-300.00","-400.00"),"2026-02","2026-03-03",SALT)

    def test_gas_and_link_only(self):
        r=gas()["readings"][0]
        self.assertEqual((r["value"],r["previous_value"],r["consumption"]),("1025","1000","25"))
        with self.assertRaises(ValueError):parser.gas_reading(mail("no-reply@abr-region.ru","Информация о передаче показаний",GAS.replace("\n25\n","\n26\n")),SALT)
        msg=mail("no-reply.astrakhan@epd.online","Платежный документ на оплату газа","Private link")
        self.assertEqual(parser.parse_message(msg,SALT,None)["status"],"link_only")
        self.assertIsNone(parser.parse_message(mail("no-reply@abr-region.ru","Восстановление пароля","irrelevant"),SALT,None))

    def test_attachment_subject_period(self):
        m=mail("inbox@astrc.ru","Квитанция за 02.2026г. по ЛС 999999","notice","Sun, 01 Mar 2026 12:41:00 +0300")
        m.add_attachment(b"%PDF-FAKE",maintype="application",subtype="pdf",filename="synthetic.pdf")
        r=parser.parse_message(m,SALT,lambda p:EIRC)
        self.assertEqual(r["status"],"complete")
        self.assertEqual(parser.period_from_subject("Счёт от ПАО «Ростелеком» за Март 2026 г."),"2026-03")


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name);self.db=self.root/"finance.db";self.out=self.root/"snap.db"
        self.patches=[patch.object(database,"DATA_DIR",self.root),patch.object(database,"DB_PATH",self.db)]
        for p in self.patches:p.start();self.addCleanup(p.stop)
        self.addCleanup(self.temp.cleanup)
        migrate_to_schema_10()

    def test_idempotent_bill_import_and_snapshot(self):
        with closing(database.get_connection()) as c,c:
            cat=c.execute("SELECT id FROM categories WHERE name='Электроэнергия'").fetchone()[0]
            tid=c.execute("INSERT INTO transactions(type,amount,category_id,comment,operation_date) VALUES ('expense',100,?,'Астраханская энергосбытовая компания','10.02.2026')",(cat,)).lastrowid
            r=ui.import_batch(c,[("mail-a",eirc()),("mail-b",gas())])
            self.assertEqual((r["bills"],r["readings"],r["recorded"]),(1,2,2))
            r=ui.import_batch(c,[("resend",eirc()),("mail-b",gas())])
            self.assertEqual(r["duplicate"],1)
            self.assertEqual(c.execute("SELECT count(*) FROM transactions").fetchone()[0],1)
            self.assertEqual(c.execute("SELECT count(*) FROM utility_bills").fetchone()[0],1)
        snapshot.export_snapshot(self.db,self.out)
        with closing(analytics.connect(self.out)) as c:
            r=analytics.utility_history(c,"2026-01-01","2026-03-31")
            bill=r["provider_bills"]["latest_reported_balances"][0]
            self.assertEqual(bill["due_including_penalty_rub"],"122.00")
            self.assertEqual(bill["ledger_payment_candidate_id"],tid)
            self.assertEqual(bill["payment_link_status"],"unique_candidate")
            self.assertEqual(r["meter_readings"]["count"],2)
            self.assertEqual(analytics.expense_summary(c,"2026-01-01","2026-03-31")["recorded_expenses_rub"],"100.00")
            self.assertEqual(c.execute("PRAGMA query_only").fetchone()[0],1)
            self.assertFalse(any(x[1] in ("event_key","fingerprint") for x in c.execute("PRAGMA table_info(utility_bills)")))

    def test_conflicts_and_invalid_document(self):
        a=gas()
        b=gas();b["readings"][0]["value"]="1026";b["readings"][0]["consumption"]="26"
        invalid=eirc();invalid["bills"][0]["due_kopecks"]=-1
        with closing(database.get_connection()) as c,c:
            result=ui.import_batch(c,[("x",a),("y",b),("z",invalid)])
            self.assertEqual(result["review"],1)
            self.assertEqual(c.execute("SELECT count(*) FROM utility_bills").fetchone()[0],0)
        snapshot.export_snapshot(self.db,self.out)
        with closing(analytics.connect(self.out)) as c:
            readings=analytics.meter_readings(c,"2026-01-01","2026-03-31")["readings"]
            self.assertTrue(all(x["reading_status"]=="conflicting_same_day" and x["consumption_since_previous_recorded_reading"] is None for x in readings))

    def test_original_pdf_archive_and_snapshot(self):
        import hashlib
        from receipts.poll_utilities import archive_pdf
        data=b"%PDF-1.4 synthetic fixture"
        spool=self.root/"spool";spool.mkdir()
        sha=archive_pdf(spool,data)
        self.assertEqual(archive_pdf(spool,data),sha)
        self.assertEqual(len(list((spool/"documents").glob("*.pdf"))),1)
        rec=eirc();rec["document_sha256"]=sha
        with closing(database.get_connection()) as c,c:
            missing=ui.import_batch(c,[("pending",rec)])
            self.assertEqual(missing["document_pending"],1)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM utility_events").fetchone()[0],0)
            r=ui.import_batch(c,[("pending",rec),("duplicate",rec)],document_loader=lambda k:ui.load_document(spool,k))
            self.assertEqual(r["documents"],1)
            self.assertEqual(c.execute("SELECT count(*) FROM utility_documents").fetchone()[0],1)
            stored=c.execute("SELECT pdf,sha256,byte_count FROM utility_documents").fetchone()
            self.assertEqual(stored[0],data);self.assertEqual(stored[1],hashlib.sha256(data).hexdigest());self.assertEqual(stored[2],len(data))
            self.assertEqual(c.execute("SELECT count(*) FROM utility_bill_documents").fetchone()[0],1)
            bad=eirc();bad["document_sha256"]="f"*64
            result=ui.import_batch(c,[("bad",bad)],document_loader=lambda k:data)
            self.assertEqual(result["review"],1)
        docs=ui.list_documents("2026-02")
        self.assertEqual(len(docs),1)
        self.assertEqual(ui.get_document(docs[0]["id"])["pdf"],data)
        self.assertIsNone(ui.get_document(99999))
        self.assertEqual(ui.list_documents("2026-01"),[])
        snapshot.export_snapshot(self.db,self.out)
        with closing(analytics.connect(self.out)) as c:
            self.assertFalse(analytics.has_table(c,"utility_documents"))
            self.assertFalse(analytics.has_table(c,"utility_document_events"))
            self.assertEqual(analytics.utility_bills(c,"2026-02-01","2026-03-31")["bills"][0]["archived_pdf_count"],1)

    def test_notifications_combine_gas_but_distinguish_events(self):
        with closing(database.get_connection()) as c,c:
            link={"source":"gas_invoice_link","status":"link_only"}
            ui.import_batch(c,[("gas-link-a",link),("gas-link-b",link),("meter",gas()),("electricity",eirc())])
        events=ui.pending_notifications()
        summary=ui.notification_summary(events)
        self.assertEqual(summary.count("Газ (Газпром"),1)
        self.assertIn("показаний: 1; писем со ссылками на счета: 2 (суммы неизвестны)",summary)
        self.assertIn("новых счетов: 1",summary)
        self.assertIn("не оплаты",summary)
        self.assertNotIn("показаний: 0",summary)
        self.assertEqual(len(events),4)

    def test_bill_revision_same_day_not_inferred(self):
        a=eirc();b=eirc();b["bills"][0]["due_kopecks"]=13000
        with closing(database.get_connection()) as c,c:ui.import_batch(c,[("x",a),("y",b)])
        snapshot.export_snapshot(self.db,self.out)
        with closing(analytics.connect(self.out)) as c:
            x=analytics.utility_bills(c,"2026-02-01","2026-03-31")["latest_reported_balances"][0]
            self.assertEqual(x["status"],"ambiguous_revision")
            self.assertIsNone(x["due_rub"])


if __name__=="__main__":unittest.main()
