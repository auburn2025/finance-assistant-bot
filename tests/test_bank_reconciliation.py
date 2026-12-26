"""Bank statement entry point using synthetic operations and temporary SQLite."""
import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bot import database
from bot.schema_migrations import migrate_to_schema_11

try:
    from bot import statement_importer as si
    from bot.bank_statement_parser import ParsedOperation
except ImportError:
    si = None


@unittest.skipIf(si is None,"application dependencies not installed")
class BankReconciliationTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        for key,val in (("DATA_DIR",self.root),("DB_PATH",self.root/"test.db")):
            p=patch.object(database,key,val);p.start();self.addCleanup(p.stop)
        migrate_to_schema_11()
        self.today=dt.date.today()
        self.period=self.today.strftime("%Y-%m")
        with database.get_connection() as c:
            self.payment=c.execute("SELECT id FROM regular_payments WHERE title=?",(database.CREDIT_PAYMENT_TITLE,)).fetchone()[0]

    def op(self,amount,description,category="Кредит"):
        return ParsedOperation(description,self.today.strftime("%d.%m.%Y"),amount,str(amount),category,True,False)

    def upload(self,name,content,operations):
        path=self.root/name
        path.write_bytes(content)
        with (patch.object(si,"get_latest_pdf",return_value=path),patch.object(si,"extract_text_from_pdf",return_value="test"),
            patch.object(si,"detect_statement_type",return_value="yandex"),patch.object(si,"parse_statement_text",return_value=operations)):
            return si.import_latest_pdf_expenses()

    def confirm(self):
        with database.get_connection() as c:
            return database.record_regular_expense(c,self.payment,self.period,self.today)

    def ledger(self):
        with database.get_connection() as c:
            return tuple(c.execute("SELECT count(*),coalesce(sum(amount),0) FROM transactions").fetchone())

    def test_credit_bank_match_repeat_different_file_and_rollback(self):
        self.assertEqual(self.confirm()[0],"created")
        payment=self.op(11000,"Погашение кредита Альфа-Банк")
        result=self.upload("first.pdf",b"synthetic A",[payment])
        self.assertEqual((result["imported_count"],result["matched_regular_payments"],result["receipt_review_count"]),(0,1,0))
        repeat=self.upload("renamed.pdf",b"synthetic A",[payment])
        self.assertTrue(repeat["already_imported"])
        another=self.upload("other.pdf",b"synthetic B",[payment])
        self.assertEqual((another["imported_count"],another["matched_regular_payments"],another["receipt_review_count"]),(0,0,1))
        self.assertEqual(self.ledger(),(1,11000))
        self.assertEqual(si.rollback_latest_pdf_import()["deleted_count"],0)
        self.assertEqual(si.rollback_latest_pdf_import()["deleted_count"],0)
        result=self.upload("renamed.pdf",b"synthetic A",[payment])
        self.assertEqual(result["matched_regular_payments"],1)
        self.assertEqual(self.ledger(),(1,11000))

    def test_review_ambiguous_mismatch_and_components(self):
        self.confirm()
        ops=[self.op(11000,"Неизвестный кредит"),self.op(11000,"Кредит другой банк"),
             self.op(6000,"Погашение кредита Альфа-Банк"),
             self.op(11000,"Погашение процентов по кредиту Альфа-Банк"),
             self.op(5000,"Погашение основного долга Альфа-Банк"),
             self.op(2000,"Погашение процентов за пользование кредитом"),
             self.op(11000,"Погашение кредита Альфа-Банк","Прочее"),
             self.op(7000,"Кредит другой банк")]
        result=self.upload("review.pdf",b"synthetic C",ops)
        self.assertEqual((result["imported_count"],result["matched_regular_payments"],result["receipt_review_count"]),(1,0,7))
        self.assertEqual(self.ledger(),(2,18000))

    def test_confirmation_after_bank_import_survives_rollback(self):
        payment=self.op(11000,"Погашение кредита Альфа-Банк")
        result=self.upload("first.pdf",b"synthetic D",[payment])
        self.assertEqual(result["imported_count"],1)
        self.assertEqual(self.confirm()[0],"existing")
        self.assertEqual(si.rollback_latest_pdf_import()["deleted_count"],0)
        self.assertEqual(self.ledger(),(1,11000))
        with database.get_connection() as c:
            self.assertIsNone(c.execute("SELECT import_id FROM transactions").fetchone()[0])

    def test_same_filename_changed_contents_does_not_silently_discard(self):
        payment=self.op(5000,"Кредит другой банк")
        self.upload("same.pdf",b"synthetic E",[payment])
        with self.assertRaises(ValueError):
            self.upload("same.pdf",b"different",[payment])
        self.assertEqual(self.ledger(),(1,5000))

    def test_overlap_with_legacy_statement_is_review_not_duplicate(self):
        # Identical amounts within one original statement are legitimate distinct operations.
        payment=self.op(1234,"Другой магазин","Продукты")
        result=self.upload("original.pdf",b"synthetic F",[payment,payment])
        self.assertEqual(result["imported_count"],2)
        with database.get_connection() as c:
            c.execute("UPDATE statement_imports SET file_sha256=NULL")
        result=self.upload("reissued.pdf",b"synthetic G",[payment,payment])
        self.assertEqual((result["imported_count"],result["receipt_review_count"]),(0,2))
        self.assertEqual(self.ledger(),(2,2468))
