import logging

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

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
