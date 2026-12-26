import datetime as dt
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch,AsyncMock

from bot import database as db
from bot.schema_migrations import migrate_to_schema_11


class RegularExpenseTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for key,value in (("DATA_DIR",Path(temp.name)),("DB_PATH",Path(temp.name)/"test.db")):
            p=patch.object(db,key,value);p.start();self.addCleanup(p.stop)
        migrate_to_schema_11()
        with closing(db.get_connection()) as c:
            self.payment=c.execute("SELECT id FROM regular_payments WHERE title=?",(db.CREDIT_PAYMENT_TITLE,)).fetchone()[0]
            self.prepare=c.execute("SELECT id FROM regular_payments WHERE day_of_month=25").fetchone()[0]
            self.utility=c.execute("SELECT id FROM regular_payments WHERE day_of_month=27 AND title!=?",(db.CREDIT_PAYMENT_TITLE,)).fetchone()[0]

    def count(self):
        with closing(db.get_connection()) as c:
            return tuple(c.execute("SELECT count(*),coalesce(sum(amount),0) FROM transactions").fetchone())

    def test_credit_once_other_reminders_only_mark_and_undo_preserves(self):
        self.assertEqual(db.mark_regular_paid(self.prepare),"marked")
        self.assertEqual(db.mark_regular_paid(self.utility),"marked")
        self.assertEqual(self.count(),(0,0))
        self.assertEqual(db.mark_regular_paid(self.payment),"created")
        self.assertEqual(db.mark_regular_paid(self.payment),"existing")
        self.assertEqual(db.mark_regular_unpaid(self.payment),"expense_kept")
        self.assertEqual(db.mark_regular_paid(self.payment),"existing")
        self.assertEqual(self.count(),(1,11000))

    def test_backfill_months_and_repeat(self):
        with closing(db.get_connection()) as c,c:
            c.execute("BEGIN IMMEDIATE")
            for _ in range(2):
                for month in range(6,13):
                    day=dt.date(2025,month,26 if month==12 else 27)
                    db.record_regular_expense(c,self.payment,day.strftime("%Y-%m"),day,planned_date=month!=12)
            self.assertEqual(c.execute("SELECT count(*) FROM regular_payment_expenses").fetchone()[0],7)
        self.assertEqual(self.count(),(7,77000))

    def test_existing_explicit_payment_is_linked_and_ambiguous_is_rejected(self):
        day=dt.date.today()
        db.add_transaction("expense",11000,"Кредит","Оплата кредита Альфа-Банк",day.strftime("%d.%m.%Y"))
        self.assertEqual(db.mark_regular_paid(self.payment),"existing")
        self.assertEqual(self.count(),(1,11000))
        with closing(db.get_connection()) as c,c:
            c.execute("DELETE FROM regular_payment_expenses")
            c.execute("UPDATE transactions SET comment='Другой кредит'")
        with self.assertRaises(ValueError):db.mark_regular_paid(self.payment)
        self.assertEqual(self.count(),(1,11000))

    def test_paid_does_not_suppress_next_month(self):
        class FakeDatetime(dt.datetime):
            @classmethod
            def now(cls,tz=None):return cls(2025,12,27,12)
        with patch.object(db,"datetime",FakeDatetime):
            self.assertEqual(db.mark_regular_paid(self.payment),"created")
            self.assertNotIn(self.payment,[x["id"] for x in db.list_upcoming_regular_payments(31)])
        class NextMonth(dt.datetime):
            @classmethod
            def now(cls,tz=None):return cls(2025,12,28,12)
        with patch.object(db,"datetime",NextMonth):
            self.assertIn(self.payment,[x["id"] for x in db.list_upcoming_regular_payments(31)])



try:
    from aiogram.types import Message,Chat,User,CallbackQuery
    from bot import menus
except ImportError:
    Message=None


@unittest.skipIf(Message is None,"aiogram not installed")
class RegularButtonTests(unittest.IsolatedAsyncioTestCase):
    async def test_old_button_uses_period_and_reports_result(self):
        msg=Message(message_id=1,date=dt.datetime.now(dt.timezone.utc),chat=Chat(id=-99,type="supergroup"),
            text="🔔 Ближайшие регулярные платежи:\n\n#5 Оплатить ЖКУ\nДата: 27.12.2025 (завтра)\n\n#6 Платёж по кредиту\nДата: 27.12.2025 (завтра)")
        callback=CallbackQuery(id="test",from_user=User(id=12,is_bot=False,first_name="test"),chat_instance="test",message=msg,data="regular_paid:6")
        with patch.object(menus,"load_settings") as settings,patch.object(menus,"mark_regular_paid",return_value="created") as mark,patch.object(Message,"answer",new=AsyncMock()) as answer,patch.object(CallbackQuery,"answer",new=AsyncMock()):
            settings.return_value.notify_chat_id=-99
            await menus.cb_regular_paid_inline(callback)
            mark.assert_called_once_with(6,"2025-12")
            self.assertIn("Расход добавлен",answer.call_args.args[0])
            mark.reset_mock()
            settings.return_value.notify_chat_id=-100
            await menus.cb_regular_paid_inline(callback)
            mark.assert_not_called()
