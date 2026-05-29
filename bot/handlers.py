import logging

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from bot.database import (
    add_category,
    add_transaction,
    get_db_status,
    get_report,
    list_categories,
    list_recent_transactions,
)

router = Router()


def parse_amount(raw_value: str) -> float:
    normalized = raw_value.replace(",", ".").replace("_", "").strip()
    amount = float(normalized)
    if amount <= 0:
        raise ValueError("Amount must be positive")
    return amount


def format_money(value: float) -> str:
    return f"{value:,.2f}".replace(",", " ").replace(".", ",") + " ₽"


def parse_transaction_command(text: str) -> tuple[float, str, str | None]:
    parts = text.split(maxsplit=3)
    if len(parts) < 3:
        raise ValueError("Not enough arguments")

    amount = parse_amount(parts[1])
    category = parts[2]
    comment = parts[3] if len(parts) > 3 else None
    return amount, category, comment


@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    await message.answer(
        "Финансовый помощник запущен.\n\n"
        "Доступно:\n"
        "/help — список команд\n"
        "/ping — проверка связи\n"
        "/db — состояние SQLite\n"
        "/categories — список категорий\n"
        "/category_add <название> — добавить категорию\n"
        "/expense <сумма> <категория> <комментарий> — добавить расход\n"
        "/income <сумма> <категория> <комментарий> — добавить доход\n"
        "/transactions — последние операции\n"
        "/report — текущий отчёт"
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
        "/category_add <название> — добавить категорию\n"
        "/expense <сумма> <категория> <комментарий> — добавить расход\n"
        "/income <сумма> <категория> <комментарий> — добавить доход\n"
        "/transactions — последние операции\n"
        "/report — отчёт по доходам и расходам\n\n"
        "Примеры:\n"
        "/expense 1500 Продукты Магнит\n"
        "/expense 11000 Кредит Альфа\n"
        "/income 124200 Прочее Зарплата"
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
        f"Transactions: {status['transaction_count']}\n"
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


@router.message(Command("expense"))
async def cmd_expense(message: Message) -> None:
    try:
        amount, category, comment = parse_transaction_command(message.text or "")
        transaction_id = add_transaction("expense", amount, category, comment)
    except ValueError as error:
        await message.answer(
            "Не удалось добавить расход.\n\n"
            "Формат:\n"
            "/expense <сумма> <категория> <комментарий>\n\n"
            "Пример:\n"
            "/expense 1500 Продукты Магнит\n\n"
            f"Ошибка: {error}"
        )
        return

    await message.answer(
        f"Расход добавлен #{transaction_id}\n"
        f"Сумма: {format_money(amount)}\n"
        f"Категория: {category}\n"
        f"Комментарий: {comment or '-'}"
    )


@router.message(Command("income"))
async def cmd_income(message: Message) -> None:
    try:
        amount, category, comment = parse_transaction_command(message.text or "")
        transaction_id = add_transaction("income", amount, category, comment)
    except ValueError as error:
        await message.answer(
            "Не удалось добавить доход.\n\n"
            "Формат:\n"
            "/income <сумма> <категория> <комментарий>\n\n"
            "Пример:\n"
            "/income 124200 Прочее Зарплата\n\n"
            f"Ошибка: {error}"
        )
        return

    await message.answer(
        f"Доход добавлен #{transaction_id}\n"
        f"Сумма: {format_money(amount)}\n"
        f"Категория: {category}\n"
        f"Комментарий: {comment or '-'}"
    )


@router.message(Command("transactions"))
async def cmd_transactions(message: Message) -> None:
    transactions = list_recent_transactions(limit=10)
    if not transactions:
        await message.answer("Операций пока нет.")
        return

    lines = []
    for item in transactions:
        sign = "-" if item["type"] == "expense" else "+"
        lines.append(
            f"#{item['id']} {sign}{format_money(float(item['amount']))} "
            f"{item['category']} — {item['comment'] or '-'}"
        )

    await message.answer("Последние операции:\n\n" + "\n".join(lines))


@router.message(Command("report"))
async def cmd_report(message: Message) -> None:
    report = get_report()
    category_lines = []
    for item in report["expenses_by_category"]:
        category_lines.append(
            f"{item['category']}: {format_money(float(item['total']))}"
        )

    if not category_lines:
        category_lines.append("Расходов пока нет.")

    await message.answer(
        "Отчёт по бюджету:\n\n"
        f"Доходы: {format_money(float(report['income_total']))}\n"
        f"Расходы: {format_money(float(report['expense_total']))}\n"
        f"Баланс: {format_money(float(report['balance']))}\n\n"
        "Расходы по категориям:\n"
        + "\n".join(category_lines)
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
        "Сообщение получил. Для ручного ввода используй команды /expense или /income."
    )
