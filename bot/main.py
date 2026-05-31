import asyncio
import logging

from aiogram import Bot, Dispatcher

from bot.config import load_settings
from bot.database import init_db
from bot.handlers import router
from bot.menus import router as menu_router
from bot.schema_migrations import migrate_to_schema_7

async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    settings = load_settings()

    migrate_to_schema_7()

    bot = Bot(token=settings.bot_token)
    dispatcher = Dispatcher()

    dispatcher.include_router(menu_router)
    dispatcher.include_router(router)
    

    logging.info("Finance Assistant Bot started")

    await dispatcher.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
