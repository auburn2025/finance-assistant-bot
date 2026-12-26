import datetime as dt
import unittest
from unittest.mock import AsyncMock, patch

try:
    from aiogram.types import Message,Chat,User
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
