import datetime as dt
import unittest
from unittest.mock import AsyncMock, patch

try:
    from aiogram import Bot
    from aiogram.types import Message, Chat, User, Update, MessageEntity, CallbackQuery, Document
    from bot import handlers, menus
    from bot.main import build_dispatcher
except ImportError:
    Message=None


@unittest.skipIf(Message is None,"aiogram not installed")
class ChatAccessTests(unittest.IsolatedAsyncioTestCase):
    async def test_dispatcher_rejects_all_unapproved_chats_and_accepts_two_group_members(self):
        with self.assertRaises(RuntimeError):
            build_dispatcher(None)
        dp=build_dispatcher(-777)
        # Global production routers may be attached by other isolated tests later.
        for router in dp.sub_routers:self.addCleanup(setattr,router,"_parent_router",None)
        bot=Bot("123456:TEST_TOKEN")
        self.addAsyncCleanup(bot.session.close)
        def msg(chat_id,kind,user_id,text="/report",document=None):
            data=dict(message_id=1,date=dt.datetime.now(dt.timezone.utc),chat=Chat(id=chat_id,type=kind),
                      from_user=User(id=user_id,is_bot=False,first_name="test"),text=text,document=document)
            if text:data["entities"]=[MessageEntity(type="bot_command",offset=0,length=len(text.split()[0]))]
            return Message(**data)
        def cb(message,data,user_id):
            return CallbackQuery(id="test",from_user=User(id=user_id,is_bot=False,first_name="test"),chat_instance="test",message=message,data=data)
        fake={"income_total":0,"expense_total":0,"balance":0,"expenses_by_category":[]}
        with patch.object(handlers,"get_report",return_value=fake) as report,patch.object(handlers,"delete_transaction",return_value=True) as delete,patch.object(handlers,"save_pdf_document",new=AsyncMock()) as upload,patch.object(menus,"get_db_status",return_value={}) as db_status,patch.object(Message,"answer",new=AsyncMock()):
            for i,(chat,kind) in enumerate(((123,"private"),(-888,"supergroup")),1):
                await dp.feed_update(bot,Update(update_id=i*10,message=msg(chat,kind,123)))
                await dp.feed_update(bot,Update(update_id=i*10+1,message=msg(chat,kind,123,"/transaction_delete 9")))
                d=Document(file_id="file",file_unique_id="unique",file_name="test.pdf",mime_type="application/pdf")
                await dp.feed_update(bot,Update(update_id=i*10+2,message=msg(chat,kind,123,None,d)))
                await dp.feed_update(bot,Update(update_id=i*10+3,callback_query=cb(msg(chat,kind,123),"admin:db",123)))
            report.assert_not_called();delete.assert_not_called();upload.assert_not_called();db_status.assert_not_called()
            for user_id in (101,202):
                await dp.feed_update(bot,Update(update_id=100+user_id,message=msg(-777,"supergroup",user_id)))
            self.assertEqual(report.call_count,2)
            await dp.feed_update(bot,Update(update_id=500,message=msg(-777,"supergroup",202,"/transaction_delete 9")))
            delete.assert_called_once_with(9)
