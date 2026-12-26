"""Entry-point tests using real application dependencies, not Telegram or mail."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bot import database, receipt_importer as ri
from bot.schema_migrations import migrate_to_schema_9
from test_receipts import receipt, BANK_DAY

try:
    from bot import statement_importer as si
    from bot.bank_statement_parser import ParsedOperation
except ImportError:
    si=None


@unittest.skipIf(si is None,"application dependencies not installed")
class PDFReceiptIntegration(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)
        self.db=self.path/"test.db"
        (self.path/"synthetic.pdf").write_bytes(b"%PDF-1.4 synthetic")
        for target,value in (("DATA_DIR",self.path),("DB_PATH",self.db)):
            p=patch.object(database,target,value);p.start();self.addCleanup(p.stop)
        self.addCleanup(self.temp.cleanup)
        migrate_to_schema_9()

    def operation(self,amount,description):
        return ParsedOperation(description,BANK_DAY,amount,str(amount),"Продукты",True,False)

    def test_import_rollback_entrypoint(self):
        with database.get_connection() as c:
            ri.import_batch(c,[("mail-1",receipt())])
        ops=[self.operation(120,"LENTA"),self.operation(55,"Other merchant"),self.operation(120,"Ambiguous store")]
        with patch.object(si,"get_latest_pdf",return_value=self.path/"synthetic.pdf"),patch.object(si,"extract_text_from_pdf",return_value="test"),patch.object(si,"detect_statement_type",return_value="yandex"),patch.object(si,"parse_statement_text",return_value=ops):
            result=si.import_latest_pdf_expenses()
            self.assertEqual((result["imported_count"],result["matched_receipts"],result["receipt_review_count"],result["total_amount"]),(1,1,1,55.0))
            self.assertTrue(si.import_latest_pdf_expenses()["already_imported"])
        rollback=si.rollback_latest_pdf_import()
        self.assertEqual(rollback["deleted_count"],1)
        with database.get_connection() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM transactions").fetchone()[0],1)
            self.assertIsNone(c.execute("SELECT bank_import_id FROM receipt_records").fetchone()[0])
            self.assertEqual(c.execute("SELECT COUNT(*) FROM receipt_bank_reconciliations").fetchone()[0],0)

    def test_receipt_added_to_bank_operation_then_rollback(self):
        with patch.object(si,"get_latest_pdf",return_value=self.path/"synthetic.pdf"),patch.object(si,"extract_text_from_pdf",return_value="test"),patch.object(si,"detect_statement_type",return_value="yandex"),patch.object(si,"parse_statement_text",return_value=[self.operation(120,"LENTA")]):
            self.assertEqual(si.import_latest_pdf_expenses()["imported_count"],1)
        with database.get_connection() as c:
            self.assertEqual(ri.import_batch(c,[("mail-1",receipt())]),{"matched":1})
        self.assertEqual(si.rollback_latest_pdf_import()["deleted_count"],0)
        with database.get_connection() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM transactions").fetchone()[0],1)
            self.assertIsNone(c.execute("SELECT import_id FROM transactions").fetchone()[0])

if __name__=="__main__":unittest.main()
