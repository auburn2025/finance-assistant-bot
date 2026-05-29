import logging

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message
from bot.database import get_db_status

router = Router()


@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    await message.answer(
        "Финансовый помощник запущен.\n\n"
        "Пока доступно:\n"
        "/help — список команд\n"
        "/ping — проверка связи"
    )


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(
        "Команды MVP:\n\n"
        "/start — запустить бота\n"
        "/help — показать помощь\n"
        "/ping — проверить, что бот работает\n\n"
        "Следующий этап: SQLite, категории расходов и ручной ввод операций."
    )


@router.message(Command("ping"))
async def cmd_ping(message: Message) -> None:
    await message.answer("pong")

@router.message(Command("db"))
async def cmd_db(message: Message) -> None:
    status = get_db_status()

    await message.answer(
        f"SQLite подключена\n\n"
        f"Schema: {status['schema_version']}\n"
        f"Path: {status['path']}"
    )

@router.message()
async def log_message(message: Message) -> None:
    user_id = message.from_user.id if message.from_user else None
    chat_id = message.chat.id
    text = message.text or ""

    logging.info(
        "Incoming message: user_id=%s chat_id=%s text=%r",
        user_id,
        chat_id,
        text,
    )

    await message.answer(
        "Сообщение получил. Обработка расходов будет добавлена на следующем этапе."
    )
