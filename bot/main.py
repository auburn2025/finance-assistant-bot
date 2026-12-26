import asyncio
import logging
import os

from aiogram import Bot, Dispatcher, F
from aiogram.types import BotCommand

from bot.config import load_settings
from bot.database import init_db
from bot.expense_wizard import router as expense_wizard_router
from bot.income_wizard import router as income_wizard_router
from bot.budget_wizard import router as budget_wizard_router
from bot.schema_migrations import migrate_to_schema_7
from bot.handlers import router
from bot.menus import router as menu_router
from bot.reminders import regular_payment_reminder_loop
from bot.receipt_loop import receipt_import_loop
from bot.utility_handlers import router as utility_router



def build_dispatcher(chat_id: int | None) -> Dispatcher:
    if chat_id is None:
        raise RuntimeError("NOTIFY_CHAT_ID is required; finance bot must have an allowed chat")
    dispatcher = Dispatcher()
    # Restrict the root observers, including all current and future subrouters.
    dispatcher.message.filter(F.chat.id == chat_id)
    dispatcher.callback_query.filter(F.message.chat.id == chat_id)
    dispatcher.include_router(utility_router)
    dispatcher.include_router(menu_router)
    dispatcher.include_router(expense_wizard_router)
    dispatcher.include_router(income_wizard_router)
    dispatcher.include_router(budget_wizard_router)
    dispatcher.include_router(router)
    return dispatcher


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    os.umask(0o077)
    settings = load_settings()
    dispatcher = build_dispatcher(settings.notify_chat_id)

    migrate_to_schema_7()

    bot = Bot(token=settings.bot_token)
    asyncio.create_task(
        regular_payment_reminder_loop(
            bot,
            settings.notify_chat_id,
            reminder_times=[
                (8, 30, 7),
                (12, 30, 1),
                (18, 15, 0),
            ],
        )
    )

    spool = os.getenv('RECEIPT_SPOOL_DIR')
    if spool:
        asyncio.create_task(receipt_import_loop(bot, settings.notify_chat_id, spool))



    logging.info("Finance Assistant Bot started")

    await bot.set_my_commands(
        [
            BotCommand(command="main", description="Главное меню"),
            BotCommand(command="report", description="Общий отчёт"),
            BotCommand(command="month_report", description="Отчёт за месяц"),
            BotCommand(command="budget_report", description="План/факт бюджета"),
            BotCommand(command="budget_limits", description="Лимиты бюджета"),
            BotCommand(command="check_limits", description="Контроль лимитов бюджета"),
            BotCommand(command="expense_wizard", description="Добавить расход кнопками"),
            BotCommand(command="income_wizard", description="Добавить доход кнопками"),
            BotCommand(command="help", description="Помощь"),
            BotCommand(command="receipt_review", description="Чеки на проверку"),
            BotCommand(command="utility_docs", description="PDF квитанций ЖКУ"),
            BotCommand(command="utility_pdf", description="Получить PDF по номеру"),
        ]
    )
    await dispatcher.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
