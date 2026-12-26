import datetime as dt
import unittest
from unittest.mock import AsyncMock, patch

try:
    from aiogram import Bot, Dispatcher
    from aiogram.types import Message,Chat,User,Update,CallbackQuery,MessageEntity
    from bot import utility_handlers as h
except ImportError:
    Message=None


@unittest.skipIf(Message is None,"aiogram not installed in host Python; run container tests")
class PDFHandlerTests(unittest.IsolatedAsyncioTestCase):
    def message(self,chat_id=123,kind="private",user_id=123,text="/utility_pdf 1"):
        return Message(message_id=1,date=dt.datetime.now(dt.timezone.utc),chat=Chat(id=chat_id,type=kind),
                       from_user=User(id=user_id,is_bot=False,first_name="test"),text=text)

    async def test_only_configured_owner_private_chat(self):
        for msg in (self.message(chat_id=-111,kind="group"),self.message(user_id=456),self.message(chat_id=456,user_id=456)):
            self.assertFalse(h.owner_chat(msg,msg.from_user.id,123))
            with patch.object(h,"load_settings") as settings,patch.object(h,"send_pdf",new=AsyncMock()) as send:
                settings.return_value.notify_chat_id=123
                settings.return_value.utility_docs_allow_group=False
                await h.cmd_utility_pdf(msg);send.assert_not_called()
        self.assertTrue(h.owner_chat(self.message(),123,123))
        self.assertFalse(h.owner_chat(self.message(),123,None))

    async def test_pdf_retrieval_uses_original_bytes(self):
        msg=self.message()
        data=b"%PDF-1.4 synthetic"
        with patch.object(h,"get_document",return_value={"pdf":data,"filename":"utility-bill-1.pdf"}),patch.object(Message,"answer_document",new=AsyncMock()) as send:
            await h.send_pdf(msg,"1")
            f=send.call_args.args[0]
            self.assertEqual(f.data,data);self.assertEqual(f.filename,"utility-bill-1.pdf")
        with patch.object(h,"get_document") as load,patch.object(Message,"answer",new=AsyncMock()):
            await h.send_pdf(msg,"../1")
            load.assert_not_called()

    async def test_configured_group_is_explicit_opt_in(self):
        message=self.message(chat_id=-111,kind="supergroup",user_id=321)
        self.assertFalse(h.owner_chat(message,321,-111))
        self.assertTrue(h.owner_chat(message,321,-111,True))
        self.assertFalse(h.owner_chat(message,321,-222,True))
        self.assertFalse(h.owner_chat(message,None,-111,True))

    async def test_group_command_and_pdf_button_through_dispatcher(self):
        from aiogram.fsm.context import FSMContext
        from aiogram.fsm.storage.base import StorageKey
        from bot.expense_wizard import ExpenseWizard, router as expense_router
        dp=Dispatcher()
        dp.include_router(h.router)
        dp.include_router(expense_router)
        bot=Bot("123456:TEST_TOKEN")
        self.addAsyncCleanup(bot.session.close)
        message=self.message(chat_id=-111,kind="supergroup",user_id=321,text="/utility_docs")
        message=message.model_copy(update={"entities":[MessageEntity(type="bot_command",offset=0,length=13)]})
        state=FSMContext(storage=dp.storage,key=StorageKey(bot_id=bot.id,chat_id=-111,user_id=321))
        await state.set_state(ExpenseWizard.waiting_for_amount)
        docs=[{"id":1,"period":"2026-11","utilities":"Электроэнергия","sources":"astrc"}]
        data=b"%PDF-1.4 synthetic"
        with patch.object(h,"load_settings") as settings,patch.object(h,"list_documents",return_value=docs),patch.object(Message,"answer",new=AsyncMock()) as answer,patch.object(CallbackQuery,"answer",new=AsyncMock()),patch.object(h,"get_document",return_value={"pdf":data,"filename":"utility-bill-1.pdf"}),patch.object(Message,"answer_document",new=AsyncMock()) as send:
            settings.return_value.notify_chat_id=-111
            settings.return_value.utility_docs_allow_group=True
            await dp.feed_update(bot,Update(update_id=1,message=message))
            button=answer.call_args.kwargs["reply_markup"].inline_keyboard[0][0]
            self.assertEqual(button.callback_data,"utility_pdf:1")
            cb=CallbackQuery(id="test",from_user=message.from_user,chat_instance="test",message=message,data=button.callback_data)
            await dp.feed_update(bot,Update(update_id=2,callback_query=cb))
            self.assertEqual(send.call_args.args[0].data,data)
            send.reset_mock()
            settings.return_value.utility_docs_allow_group=False
            await dp.feed_update(bot,Update(update_id=3,callback_query=cb))
            send.assert_not_called()
        self.assertEqual(await state.get_state(),ExpenseWizard.waiting_for_amount.state)
