# All fixtures below are synthetic and use fictional fiscal/account identifiers.
import asyncio
import sys
import unittest
from contextlib import contextmanager
from unittest.mock import patch
from email.message import EmailMessage

import server
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

BEELINE = [
'ООО "АГРОТОРГ"', 'Дата', 'Время', '23.12.2026', '11:20', 'КАССОВЫЙ ЧЕК', 'Приход',
'1', 'Молоко 1л', 'Цена * Кол', '100.00 * 1 шт. = 100.00',
'2', 'Сыр', 'Цена * Кол', '200.00 * 0.5 кг = 100.00',
'Итог', '200.00', 'ФД', '10', 'ФН', '1234567890123456', 'ФПД', '100',
'Телефон: 00000000000'
]
MAGNIT = [
'КАССОВЫЙ ЧЕК', 'ПРИХОД', 'АО "Тандер"', '23.12.2026 10:00',
'НАИМ. ПР.', 'КОЛИЧ. ПР.', 'Ц. ЗА ЕД. ПР.', 'СУММА ПР.',
'Хлеб', '1', '20.00', '20.00', 'ПРИЗНАК ПР. РАСЧЕТА','ТОВАР',
'МЕРА КОЛИЧЕСТВА ПР. РАСЧЕТА', 'шт. или ед.',
'Хлеб', '1', '20.00', '20.00', 'ПРИЗНАК ПР. РАСЧЕТА','ТОВАР',
'МЕРА КОЛИЧЕСТВА ПР. РАСЧЕТА', 'шт. или ед.',
'ИТОГО:', '40.00', 'N ФД:', '11', 'N ФН:', '1234567890123456', 'ФП', '101'
]
def mail(sender, lines):
    msg=EmailMessage()
    msg["From"]=sender
    msg["Subject"]="Чек"
    msg.set_content("\n".join(lines))
    return msg.as_bytes()

class FakeIMAP:
    def __init__(self):
        self.body_fetched=[]
        self.receipts = {1:mail('ofdreceipt@beeline.ru',BEELINE), 2:mail('attacker@example.invalid',BEELINE)}
    def uid(self, command, *args):
        if command=="SEARCH":
            return "OK",[b"1 2"] if 'ofdreceipt@beeline.ru' in args else [b""]
        uid=int(args[0]); section=args[1]
        if section=="(RFC822.SIZE)":
            return "OK",[b"1 (RFC822.SIZE 2000)"]
        if "HEADER.FIELDS" in section:
            return "OK",[(b"x",self.receipts[uid].split(b"\n\n")[0]+b"\n\n")]
        if section=="(BODY.PEEK[])":
            self.body_fetched.append(uid)
            return "OK",[(b"x",self.receipts[uid])]
        raise AssertionError((command,args))

class Tests(unittest.TestCase):
    def test_receipt_formats(self):
        r=server.receipt_status(BEELINE,"beeline")
        self.assertEqual(r["total"],"200.00")
        self.assertEqual(r["items"][1]["quantity"],"0.5")
        self.assertNotIn("00000000000",str(r))
        m=server.receipt_status(MAGNIT,"magnit")
        self.assertEqual(m["total"],"40.00")
        self.assertEqual(len(m["items"]),2)
    def test_refund_mismatch_unknown(self):
        lines=[s if s!="Приход" else "Возврат прихода" for s in BEELINE]
        self.assertEqual(server.receipt_status(lines,"beeline")["type"],"return")
        lines=[s if s!="200.00" else "201.00" for s in BEELINE]
        self.assertEqual(server.receipt_status(lines,"beeline")["detail_status"],"sum_mismatch")
        self.assertEqual(server.receipt_status(["Скачать чек"],"ozon")["detail_status"],"link_only")
        self.assertEqual(server.receipt_status([], "ofd")["detail_status"],"store_not_supported")
    def test_new_formats(self):
        taxcom=['ООО "Лента"','КАССОВЫЙ ЧЕК №:','79','10.03.26 12:34','ПРИХОД',
                 'Апельсины',';','кг','1.95','x','99.99','194.98','Признак предмета расчета',
                 'Напиток',';','шт.','[М+]','1','x','23.99','23.99','Признак предмета расчета',
                 'ИТОГО:','218.97','№ ФН:','1234567890123456','№ ФД:','78','ФП','1234567']
        result=server.receipt_status(taxcom,'taxcom')
        self.assertEqual(result['total'],'218.97')
        self.assertEqual(result['items'][1]['unit'],'шт.')
        self.assertEqual(result['receipt_date_local'],'2026-03-10')
        ofd=["Покупка","от 10 Марта 2026, 12:34 на","123,","45","₽","1 позиции","у",
             "ООО \"О'КЕЙ\"","1.","Тестовый товар","1 шт. × 123,45 ₽","123,45 ₽",
             "ФН","1234567890123456","ФД","77","ФПД","1234567","Время","10 Марта 2026, 12:34"]
        result=server.receipt_status(ofd,'ofd')
        self.assertEqual(result['total'],'123.45')
        self.assertEqual(result['receipt_date_local'],'2026-03-10')
        lenta=[x if x!="ООО \"О'КЕЙ\"" else 'ООО "Лента"' for x in ofd]
        self.assertEqual(server.receipt_status(lenta,"ofd")["store"],"Лента")
        self.assertEqual(server.receipt_status(['ООО "ЯНДЕКС ПЛЮС"'],'yandex_ofd')['detail_status'],'incomplete_fiscal_data')
    def test_services(self):
        food=['Кассовый чек / приход','ООО "Яндекс.Еда"','Когда','11 дек 2026','14:24','Салат',
              '12.00 ₽ × 2 =','24.00 ₽','2 шт. или ед.','Итого','24.00 ₽','Безналичными','24.00 ₽',
              'Серийный номер ФН','1234567890123456','Номер ФД','17','ФПД','100']
        r=server.receipt_status(food,"yandex_ofd")
        self.assertEqual((r["total"],r["items"][0]["quantity"],r["store"]),("24.00","2","Яндекс Еда"))
        unpaid=food.copy();unpaid[unpaid.index("Безналичными")+1]="0.00 ₽"
        self.assertEqual(server.receipt_status(unpaid,"yandex_ofd")["detail_status"],"payment_not_confirmed")
        plus=['Кассовый чек / Приход','ООО "ЯНДЕКС ПЛЮС"','Когда','10 мар 2026','12:34','Подписка Яндекс Плюс',
              '1234.00 ₽','× 1.000 =','1234.00 ₽','Итого','1234.00 ₽','Безналичными','1234.00 ₽',
              'Серийный номер ФН','1234567890123456','Номер ФД','18','ФПД','101']
        self.assertEqual(server.receipt_status(plus,"yandex_ofd")["total"],"1234.00")
        rt=['ПАО "РОСТЕЛЕКОМ"','Кассовый чек.','Приход','10.03.2026 12:34','1.','Аванс за услуги связи: 123456789012',
            '111.00','1','111.00','ИТОГО:','111.00','Безналичными','111.00',
            '№ ФД: 19','№ ФН: 1234567890123456','ФПД: 102']
        r=server.receipt_status(rt,"first_ofd")
        self.assertEqual(r["total"],"111.00")
        self.assertNotIn("Аванс за услуги связи: 123456789012",str(r))
        sb=['ООО "ГАЗПРОМ МЕЖРЕГИОНГАЗ ТЕСТ"','Кассовый чек 22','10.03.26 12:34','Приход',
            'Газоснабжение природным газом (ЛС 123456789012)','1234.56 x 1.000','1234.56',
            'ИТОГО','1 234.56','БЕЗНАЛИЧНЫМИ','1 234.56','ФН 1234567890123456','ФП 103','ФД 20']
        od=['ООО "ГАЗПРОМ МЕЖРЕГИОНГАЗ ТЕСТ"','Кассовый чек.','Приход','10.03.2026 12:34:00',
            '1. Газоснабжение природным газом (ЛС 123456789012)','Услуга. Полный расчет','1234,56 × 1,0','1234,56',
            'ИТОГО','= 1234,56','БЕЗНАЛИЧНЫМИ','1234,56','№ ФН 1234567890123456','ФПД 103','№ ФД 20']
        a=server.receipt_status(sb,"saby"); b=server.receipt_status(od,"odata")
        self.assertEqual(a["total"],"1234.56")
        self.assertEqual(a["fiscal"],b["fiscal"])
        self.assertNotIn("ЛС",str(a))
        self.assertEqual(server.receipt_status([],"utility_bill")["detail_status"],"bill_not_payment")
    def test_extended_lenta_and_gas(self):
        lenta=['Кассовый чек / Приход','ООО "Лента"','Номер ФД:','#','42','ДАТА ВЫДАЧИ','10.03.26 12:34',
               'ФН 1234567890123456','ФПД 1234567','Товар A','0,5 X 100.00','в т.ч. СУММА НДС 10% = 4.55','= 50.00',
               'ПРИЗНАК СПОСОБА РАСЧЕТА','ПОЛНЫЙ РАСЧЕТ','ПРИЗНАК ПРЕДМЕТА РАСЧЕТА','ТОВАР','Мера кол-ва предмета расчета','кг',
               'Подарок','1 X 0.00','в т.ч. СУММА НДС 22% = 0.00','= 0.00','ПРИЗНАК ПРЕДМЕТА РАСЧЕТА','ТОВАР','Мера кол-ва предмета расчета','шт.',
               'ИТОГ','50.00','Наличными','0.00','Безналичными','50.00']
        r=server.receipt_status(lenta,'ofd')
        self.assertEqual((r["store"],r["total"],len(r["items"])),("Лента","50.00",2))
        self.assertEqual(r["items"][0]["quantity"],"0.5")
        bad=lenta.copy();bad[bad.index("= 50.00")]="= 49.00"
        self.assertEqual(server.receipt_status(bad,"ofd")["detail_status"],"sum_mismatch")
        gas=['Общество с ограниченной ответственностью "ГАЗПРОМ МЕЖРЕГИОНГАЗ ТЕСТ"','Кассовый чек.','Приход','10.03.2026 12:34:00','1.',
             'Газоснабжение природным газом (ЛС 123456789012)','200,00','1,0','200,00','Услуга','Полный расчет','2.',
             'Пеня за газ (ЛС 123456789012)','5,3','1,0','5,30','Услуга','Полный расчет','ИТОГО:','205,30','Безналичными:','205,30',
             '№ ФН 1234567890123456','№ ФД 43','ФПД 1234567']
        r=server.receipt_status(gas,"odata")
        self.assertEqual((r["total"],len(r["items"])),("205.30",2))
        self.assertEqual(r["items"][1]["name"],"Пеня за газ")
        self.assertNotIn("123456789012)",str(r))
    def test_waste_and_store_without_legal_name(self):
        waste=['Кассовый чек / Приход','ТЕСТОВЫЙ РЕГОПЕРАТОР','Номер ФД:','#','42','ДАТА ВЫДАЧИ','10.03.26 12:34',
               'ФН 1234567890123456','ФПД 1234567','Пени','1 X 5.00','= 5.00','ПРИЗНАК ПРЕДМЕТА РАСЧЕТА','УСЛУГА','Мера кол-ва предмета расчета','ед.',
               'Оплата жилищно-коммунальной услуги "Обращение с ТКО"','1 X 100.00','= 100.00','ПРИЗНАК ПРЕДМЕТА РАСЧЕТА','УСЛУГА','Мера кол-ва предмета расчета','ед.',
               'ИТОГ','105.00','Наличными','0.00','Безналичными','105.00']
        r=server.receipt_status(waste,'ofd')
        self.assertEqual((r["store"],r["total"]),("Вывоз мусора","105.00"))
        lines=[x for x in BEELINE if "АГРОТОРГ" not in x]
        lines[0:0]=["Место расчетов","Тест - Пятерочка"]
        r=server.receipt_status(lines,"beeline")
        self.assertEqual((r["store"],r["seller"]),("Пятёрочка","Не указан"))
    def test_excluded_non_store(self):
        self.assertEqual(server.receipt_status(['ООО "ЛУКОЙЛ-Югнефтепродукт"'],"ofd")["detail_status"],"out_of_scope")
        self.assertEqual(server.receipt_status(['ООО "ЛЕСТА ГЕЙМС ЭДЖЕНСИ"'],"taxcom")["detail_status"],"out_of_scope")
    def test_sender_filter(self):
        fake=FakeIMAP()
        @contextmanager
        def factory():
            yield fake
        with patch.object(server,"mailbox",factory):
            r=server.search_receipts("2026-12-19","2026-12-25")
        self.assertEqual(fake.body_fetched,[1])
        self.assertEqual(r["records"][0]["detail_status"],"sender_not_allowlisted")
        self.assertEqual(r["records"][1]["detail_status"],"complete")
    def test_gmail_separate_source(self):
        fake=FakeIMAP()
        @contextmanager
        def factory(mail_source):
            self.assertEqual(mail_source,"gmail")
            yield fake
        with patch.object(server,"mailbox",factory):
            r=server.search_gmail_receipts("2026-12-19","2026-12-25")
        self.assertEqual(r["mail_source"],"gmail")
        self.assertEqual(r["mailbox"],"All Mail")
        self.assertEqual(fake.body_fetched,[1])
        self.assertEqual(r["records"][1]["total"],"200.00")
    def test_dates(self):
        with self.assertRaises(ValueError): server.bounded_dates("2026-12-25","2026-12-24")
        with self.assertRaises(ValueError): server.bounded_dates("2020-01-01","2026-12-25")
    def test_mcp_transport(self):
        async def run():
            async with stdio_client(StdioServerParameters(command=sys.executable,args=["server.py"])) as (read,write):
                async with ClientSession(read,write) as session:
                    await session.initialize()
                    tools=(await session.list_tools()).tools
                    self.assertEqual([x.name for x in tools],["search_receipts","search_gmail_receipts"])
                    self.assertTrue(all(x.annotations.readOnlyHint for x in tools))
                    self.assertTrue(tools[0].annotations.readOnlyHint)
                    res=await session.call_tool("search_receipts",{"start_date":"2026-12-25","end_date":"2026-12-24"})
                    self.assertTrue(res.isError)
        asyncio.run(run())
if __name__=="__main__":
    unittest.main()
