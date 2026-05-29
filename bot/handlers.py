import logging

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from bot.database import add_category, get_db_status, list_categories

router = Router()


@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    await message.answer(
        "Финансовый помощник запущен.\n\n"
        "Доступно:\n"
        "/help — список команд\n"
        "/ping — проверка связи\n"
        "/db — состояние SQLite\n"
        "/categories — список категорий\n"
        "/category_add <название> — добавить категорию"
    )


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(
        "Команды:\n\n"
        "/start — запустить бота\n"
        "/help — показать помощь\n"
        "/ping — проверить, что бот работает\n"
        "/db — проверить SQLite\n"
        "/categories — показать категории бюджета\n"
        "/category_add <название> — добавить категорию\n\n"
        "Пример:\n"
        "/category_add Подписки"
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
        f"Categories: {status['category_count']}\n"
        f"Path: {status['path']}"
    )


@router.message(Command("categories"))
async def cmd_categories(message: Message) -> None:
    categories = list_categories()
    lines = [f"{index}. {name}" for index, name in enumerate(categories, start=1)]

    await message.answer(
        "Категории бюджета:\n\n" + "\n".join(lines)
    )


@router.message(Command("category_add"))
async def cmd_category_add(message: Message) -> None:
    command_parts = (message.text or "").split(maxsplit=1)
    if len(command_parts) < 2:
        await message.answer(
            "Укажи название категории.\n\n"
            "Пример:\n"
            "/category_add Подписки"
        )
        return

    category_name = command_parts[1]
    created = add_category(category_name)

    if created:
        await message.answer(f"Категория добавлена: {category_name}")
    else:
        await message.answer(f"Такая категория уже есть: {category_name}")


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
        "Сообщение получил. Ручной ввод расходов будет добавлен на следующем этапе."
    )
