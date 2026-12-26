from datetime import datetime
from pathlib import Path

import logging

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import FSInputFile, Message
from bot.file_storage import list_uploaded_files, save_pdf_document
from bot.pdf_parser import get_latest_pdf_text
from bot.bank_statement_parser import build_statement_preview, parse_statement_text
from bot.pdf_parser import extract_text_from_pdf, get_latest_pdf
from bot.statement_importer import (
    import_latest_pdf_expenses,
    list_import_markers,
    rollback_latest_pdf_import,
)


from bot.export_service import export_transactions_csv
from bot.calendar_service import sync_regular_payments_to_calendar
from bot.config import load_settings
from bot.database import (
    add_category,
    add_classification_rule,
    add_regular_payment,
    add_transaction,
    classify_text,
    get_db_status,
    get_report,
    list_categories,
    list_classification_rules,
    export_classification_rules_to_csv,
    list_recent_transactions,
    list_regular_payments,
    list_upcoming_regular_payments,
    mark_regular_paid,
    get_month_report,
    set_budget_limit,
    get_budget_limits,
    get_budget_report,
    check_budget_limits,
    delete_transaction,
    update_transaction_category,
    create_database_backup,
    mark_regular_unpaid,
)


router = Router()


def parse_amount(raw_value: str) -> float:
    normalized = raw_value.replace(",", ".").replace("_", "").strip()
    amount = float(normalized)
    if amount <= 0:
        raise ValueError("Amount must be positive")
    return amount


def format_money(value: float | None) -> str:
    if value is None:
        return "без суммы"
    return f"{value:,.2f}".replace(",", " ").replace(".", ",") + " ₽"

def build_limit_warning_text(category: str) -> str | None:
    now = datetime.now()
    items = check_budget_limits(now.year, now.month)

    target = None
    for item in items:
        if str(item["category"]).lower() == category.lower():
            target = item
            break

    if target is None:
        return None

    status = target.get("status")
    percent = float(target["percent"])

    if status not in ("yellow", "red") and percent < 80:
        return None

    icon = "🔴" if percent >= 100 else "🟡"

    actual = float(target["actual"])
    limit = float(target["limit"])
    delta = actual - limit

    if delta > 0:
        delta_text = f"Перерасход: {format_money(delta)}"
    else:
        delta_text = f"Осталось: {format_money(abs(delta))}"

    return (
        f"{icon} Контроль лимита\n\n"
        f"Категория: {target['category']}\n"
        f"Лимит: {format_money(limit)}\n"
        f"Факт: {format_money(actual)}\n"
        f"Использовано: {percent}%\n"
        f"{delta_text}"
    )

def build_budget_import_warning_text() -> str | None:
    now = datetime.now()
    items = check_budget_limits(now.year, now.month)

    risky_items = [
        item for item in items
        if item["status"] in ("yellow", "red")
    ]

    if not risky_items:
        return None

    lines = []

    for item in risky_items:
        icon = "🔴" if item["status"] == "red" else "🟡"

        actual = float(item["actual"])
        limit = float(item["limit"])
        percent = float(item["percent"])
        delta = actual - limit

        if delta > 0:
            delta_text = f"Перерасход: {format_money(delta)}"
        else:
            delta_text = f"Осталось: {format_money(abs(delta))}"

        lines.append(
            f"{icon} {item['category']}\n"
            f"{percent}% — {format_money(actual)} из {format_money(limit)}\n"
            f"{delta_text}"
        )

    return (
        "⚠️ После импорта есть категории у лимита или выше:\n\n"
        + "\n\n".join(lines)
    )

def parse_transaction_command(text: str) -> tuple[float, str, str | None]:
    parts = text.split(maxsplit=3)
    if len(parts) < 3:
        raise ValueError("Not enough arguments")

    amount = parse_amount(parts[1])
    category = parts[2]
    comment = parts[3] if len(parts) > 3 else None
    return amount, category, comment

def parse_quick_expense_command(text: str) -> tuple[float, str, str | None]:
    payload = text.replace("/quick_expense", "", 1).strip()

    parts = [part.strip() for part in payload.split("=>")]

    if len(parts) < 2:
        raise ValueError(
            "Формат: /quick_expense <сумма> => <категория> => <комментарий>"
        )

    amount = parse_amount(parts[0])
    category = parts[1]
    comment = parts[2] if len(parts) >= 3 and parts[2] else None

    if not category:
        raise ValueError("Категория не должна быть пустой")

    return amount, category, comment


def parse_regular_add_command(text: str) -> tuple[int, float | None, str | None, str]:
    parts = text.split(maxsplit=4)
    if len(parts) < 5:
        raise ValueError("Not enough arguments")

    day = int(parts[1])
    amount_raw = parts[2]
    amount = None if amount_raw in ("-", "нет", "none") else parse_amount(amount_raw)
    category = None if parts[3] in ("-", "нет", "none") else parts[3]
    title = parts[4]
    return day, amount, category, title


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
        "/report — текущий отчёт\n"
        "/regular — регулярные платежи\n"
        "/regular_paid <id> — отметить регулярный платёж\n"
        "/regular_unpaid <id> — отметить регулярный платёж невыполненным\n"
        "/regular_add <день> <сумма|- > <категория|- > <название> — добавить регулярный платёж\n"
        "/rules — правила классификации\n"
        "/rule_add <категория> <ключевое слово> — добавить правило\n"
        "/classify <текст> — проверить категорию\n"
        "/calendar_sync — синхронизировать регулярные платежи с Google Calendar"
        "/uploads — последние загруженные PDF\n"
        "/learn <ключ> => <категория> — обучить классификацию\n"
        "/budget_set — Установить лимиты бюджета\n"
        "/budget_limits — Показать лимиты бюджета\n"
        "/budget_report — Показать отчёт по бюджету\n"
        "/transaction_delete <id> — удалить операцию\n"
    )


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(
        "Команды:\n\n"
        "/start — запустить бота\n"
        "/help — показать помощь\n"
        "/ping — проверить, что бот работает\n"
        "/db — проверить SQLite\n"
        "/backup — создать резервную копию базы данных\n"
        "/export_transactions — экспортировать все операции в CSV\n"
        "/export_month MM.YYYY — экспортировать операции за месяц в CSV\n"
        "/dashboard — скачать локальный HTML-dashboard\n"
        "/categories — показать категории бюджета\n"
        "/category_add <название> — добавить категорию\n"
        "/expense <сумма> <категория> <комментарий> — добавить расход\n"
        "/income <сумма> <категория> <комментарий> — добавить доход\n"
        "/transactions — последние операции\n"
        "/report — отчёт по доходам и расходам\n"
        "/regular — показать регулярные платежи\n"
        "/regular_paid <id> — отметить регулярный платёж выполненным\n"
        "/regular_add <день> <сумма|- > <категория|- > <название> — добавить регулярный платёж\n"
        "/rules — показать правила классификации\n"
        "/rule_add <категория> <ключевое слово> — добавить правило\n"
        "/classify <текст> — проверить классификацию\n"
        "/transaction_category <id> => <категория> — изменить категорию операции\n"
        "/budget_set — Установить лимиты бюджета\n"
        "/budget_limits — Показать лимиты бюджета\n"
        "/budget_report — Показать отчёт по бюджету\n"
        "/transaction_delete <id> — удалить операцию\n"
        "/quick_expense — быстро добавить расход <сумма> Формат:=> <категория> => <комментарий>\n"
        "/calendar_sync — создать события Google Calendar из регулярных платежей\n"
        "/upcoming — показать ближайшие платежи\n\n"
        "Примеры:\n"
        "/expense 1500 Продукты Магнит\n"
        "/income 124200 Прочее Зарплата\n"
        "/regular_paid 6\n"
        "/regular_add 15 500 Интернет Оплата хостинга\n"
        "/rule_add Продукты FixPrice\n"
        "/classify Покупка Магнит 1200"
        "/uploads — показать последние загруженные PDF\n"
        "/learn LUKOIL => Автомобиль / бензин\n"
        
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
        f"Regular: {status['regular_count']}\n"
        f"Rules: {status['rules_count']}\n"
        f"Path: {status['path']}"
    )

@router.message(Command("backup"))
async def cmd_backup(message: Message) -> None:
    try:
        result = create_database_backup()
    except Exception as error:
        await message.answer(
            f"Не удалось создать backup.\n\nОшибка: {error}"
        )
        return

    size_kb = float(result["size_bytes"]) / 1024

    await message.answer(
        "Backup создан.\n\n"
        f"Файл: {result['file_name']}\n"
        f"Путь: {result['path']}\n"
        f"Размер: {size_kb:.1f} KB"
    )

@router.message(Command("categories"))
async def cmd_categories(message: Message) -> None:
    categories = list_categories()
    lines = [f"{index}. {name}" for index, name in enumerate(categories, start=1)]

    await message.answer("Категории бюджета:\n\n" + "\n".join(lines))


@router.message(Command("category_add"))
async def cmd_category_add(message: Message) -> None:
    command_parts = (message.text or "").split(maxsplit=1)
    if len(command_parts) < 2:
        await message.answer("Укажи название категории.\n\nПример:\n/category_add Подписки")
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
            "Формат:\n/expense <сумма> <категория> <комментарий>\n\n"
            "Пример:\n/expense 1500 Продукты Магнит\n\n"
            f"Ошибка: {error}"
        )
        return

    await message.answer(
        f"Расход добавлен #{transaction_id}\n"
        f"Сумма: {format_money(amount)}\n"
        f"Категория: {category}\n"
        f"Комментарий: {comment or '-'}"
    )

    warning = build_limit_warning_text(category)
    if warning:
        await message.answer(warning)

@router.message(Command("quick_expense"))
async def cmd_quick_expense(message: Message) -> None:
    try:
        amount, category, comment = parse_quick_expense_command(message.text or "")
        transaction_id = add_transaction("expense", amount, category, comment)
    except ValueError as error:
        await message.answer(
            "Не удалось добавить расход.\n\n"
            "Формат:\n"
            "/quick_expense <сумма> => <категория> => <комментарий>\n\n"
            "Примеры:\n"
            "/quick_expense 150 => Продукты => Магнит\n"
            "/quick_expense 2000 => Автомобиль / бензин => Газпром АЗС\n\n"
            f"Ошибка: {error}"
        )
        return

    await message.answer(
        f"Расход добавлен #{transaction_id}\n"
        f"Сумма: {format_money(amount)}\n"
        f"Категория: {category}\n"
        f"Комментарий: {comment or '-'}"
    )

    warning = build_limit_warning_text(category)
    if warning:
        await message.answer(warning)

@router.message(Command("income"))
async def cmd_income(message: Message) -> None:
    try:
        amount, category, comment = parse_transaction_command(message.text or "")
        transaction_id = add_transaction("income", amount, category, comment)
    except ValueError as error:
        await message.answer(
            "Не удалось добавить доход.\n\n"
            "Формат:\n/income <сумма> <категория> <комментарий>\n\n"
            "Пример:\n/income 124200 Прочее Зарплата\n\n"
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


@router.message(Command("transaction_delete"))
async def cmd_transaction_delete(message: Message) -> None:
    parts = (message.text or "").split(maxsplit=1)

    if len(parts) < 2:
        await message.answer(
            "Укажи id операции.\n\n"
            "Пример:\n"
            "/transaction_delete 174"
        )
        return

    try:
        transaction_id = int(parts[1])
    except ValueError:
        await message.answer("id операции должен быть числом.")
        return

    deleted = delete_transaction(transaction_id)

    if not deleted:
        await message.answer(f"Операция #{transaction_id} не найдена.")
        return

    await message.answer(f"Операция #{transaction_id} удалена.")

@router.message(Command("transaction_category"))
async def cmd_transaction_category(message: Message) -> None:
    raw_text = message.text or ""
    payload = raw_text.replace("/transaction_category", "", 1).strip()

    if "=>" not in payload:
        await message.answer(
            "Формат:\n"
            "/transaction_category <id> => <категория>\n\n"
            "Пример:\n"
            "/transaction_category 177 => Доходы / зарплата"
        )
        return

    raw_id, category = [part.strip() for part in payload.split("=>", 1)]

    try:
        transaction_id = int(raw_id)
    except ValueError:
        await message.answer("id операции должен быть числом.")
        return

    if not category:
        await message.answer("Категория не должна быть пустой.")
        return

    try:
        updated = update_transaction_category(transaction_id, category)
    except ValueError as error:
        await message.answer(f"Не удалось изменить категорию.\n\nОшибка: {error}")
        return

    if not updated:
        await message.answer(f"Операция #{transaction_id} не найдена.")
        return

    await message.answer(
        f"Категория операции #{transaction_id} изменена.\n\n"
        f"Новая категория: {category}"
    )

@router.message(Command("report"))
async def cmd_report(message: Message) -> None:
    report = get_report()
    category_lines = []
    for item in report["expenses_by_category"]:
        category_lines.append(f"{item['category']}: {format_money(float(item['total']))}")

    if not category_lines:
        category_lines.append("Расходов пока нет.")

    await message.answer(
        "Отчёт по бюджету:\n\n"
        f"Доходы: {format_money(float(report['income_total']))}\n"
        f"Расходы: {format_money(float(report['expense_total']))}\n"
        f"Баланс: {format_money(float(report['balance']))}\n\n"
        "Расходы по категориям:\n" + "\n".join(category_lines)
    )

@router.message(Command("export_transactions"))
async def cmd_export_transactions(message: Message) -> None:
    result = export_transactions_csv()
    path = Path(result["path"])

    try:
        await message.answer_document(
            FSInputFile(
                path,
                filename=result["file_name"],
            ),
            caption=f"Экспорт операций: {result['rows_count']} строк.",
        )
    finally:
        path.unlink(missing_ok=True)

@router.message(Command("export_month"))
async def cmd_export_month(message: Message) -> None:
    parts = (message.text or "").split(maxsplit=1)

    if len(parts) < 2:
        await message.answer(
            "Укажи месяц.\n\n"
            "Пример:\n"
            "/export_month 05.2026"
        )
        return

    raw_period = parts[1].strip()

    try:
        raw_month, raw_year = raw_period.split(".", 1)
        month = int(raw_month)
        year = int(raw_year)

        if month < 1 or month > 12:
            raise ValueError
    except ValueError:
        await message.answer(
            "Некорректный период.\n\n"
            "Формат:\n"
            "/export_month MM.YYYY\n\n"
            "Пример:\n"
            "/export_month 05.2026"
        )
        return

    result = export_transactions_csv(year=year, month=month)
    path = Path(result["path"])

    try:
        await message.answer_document(
            FSInputFile(
                path,
                filename=result["file_name"],
            ),
            caption=f"Экспорт операций за {month:02d}.{year}: {result['rows_count']} строк.",
        )
    finally:
        path.unlink(missing_ok=True)

@router.message(Command("regular"))
async def cmd_regular(message: Message) -> None:
    payments = list_regular_payments()
    if not payments:
        await message.answer("Регулярных платежей пока нет.")
        return

    lines = []
    for item in payments:
        amount = format_money(float(item["amount"])) if item["amount"] is not None else "без суммы"
        last_paid = item["last_paid_at"] or "не отмечено"
        status = "✅ выполнено" if item.get("is_paid_for_period") else "⏳ ожидает"
        category = item["category"] or "без категории"
        lines.append(
            f"#{item['id']} — {item['day_of_month']} число — {item['title']}\n"
            f"   Статус: {status}\n"
            f"   Сумма: {amount}\n"
            f"   Категория: {category}\n"
            f"   Последнее выполнение: {last_paid}"
        )

    await message.answer("Регулярные платежи:\n\n" + "\n".join(lines))

@router.message(Command("regular_unpaid"))
async def cmd_regular_unpaid(message: Message) -> None:
    parts = (message.text or "").split(maxsplit=1)

    if len(parts) < 2:
        await message.answer(
            "Укажи id регулярного платежа.\n\n"
            "Пример:\n"
            "/regular_unpaid 1"
        )
        return

    try:
        payment_id = int(parts[1])
    except ValueError:
        await message.answer("id должен быть числом.")
        return

    if message.chat.id!=load_settings().notify_chat_id:return
    updated = mark_regular_unpaid(payment_id)

    if not updated:
        await message.answer(f"Регулярный платёж #{payment_id} не найден.")
        return

    text=f"Отметка выполнения регулярного платежа #{payment_id} снята."
    if updated=="expense_kept":text+=" Уже учтённый расход сохранён; дубля не будет."
    await message.answer(text)

@router.message(Command("upcoming"))
async def cmd_upcoming(message: Message) -> None:
    parts = (message.text or "").split(maxsplit=1)

    days_ahead = 7
    if len(parts) == 2:
        try:
            days_ahead = int(parts[1])
        except ValueError:
            await message.answer("Количество дней должно быть числом.\n\nПример:\n/upcoming 14")
            return

    payments = list_upcoming_regular_payments(days_ahead)

    if not payments:
        await message.answer(f"Ближайших платежей на {days_ahead} дней нет.")
        return

    lines = []
    for item in payments:
        amount = format_money(float(item["amount"])) if item["amount"] is not None else "без суммы"
        category = item["category"] or "без категории"

        if int(item["days_left"]) == 0:
            left_text = "сегодня"
        elif int(item["days_left"]) == 1:
            left_text = "завтра"
        else:
            left_text = f"через {item['days_left']} дн."

        lines.append(
            f"#{item['id']} {item['title']}\n"
            f"Дата: {item['due_date']} ({left_text})\n"
            f"Сумма: {amount}\n"
            f"Категория: {category}"
        )

    await message.answer(
        f"Ближайшие платежи на {days_ahead} дней:\n\n"
        + "\n\n".join(lines)
    )

@router.message(Command("regular_paid"))
async def cmd_regular_paid(message: Message) -> None:
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("Укажи id регулярного платежа.\n\nПример:\n/regular_paid 6")
        return

    try:
        payment_id = int(parts[1])
    except ValueError:
        await message.answer("id должен быть числом.")
        return

    if message.chat.id!=load_settings().notify_chat_id:return
    try:
        updated=mark_regular_paid(payment_id)
    except ValueError as exc:
        await message.answer(str(exc));return
    if updated:
        text=f"Регулярный платёж #{payment_id} отмечен выполненным."
        if updated=="created":text+=" Расход добавлен."
        elif updated=="existing":text+=" Расход уже учтён; дубль не создан."
        await message.answer(text)
    else:
        await message.answer(f"Регулярный платёж #{payment_id} не найден.")


@router.message(Command("regular_add"))
async def cmd_regular_add(message: Message) -> None:
    try:
        day, amount, category, title = parse_regular_add_command(message.text or "")
        payment_id = add_regular_payment(title, day, amount, category)
    except ValueError as error:
        await message.answer(
            "Не удалось добавить регулярный платёж.\n\n"
            "Формат:\n/regular_add <день> <сумма|- > <категория|- > <название>\n\n"
            "Примеры:\n/regular_add 15 500 Интернет Оплата хостинга\n"
            "/regular_add 11 - Прочее Разобрать выписки\n\n"
            f"Ошибка: {error}"
        )
        return

    await message.answer(
        f"Регулярный платёж добавлен #{payment_id}\n"
        f"День месяца: {day}\n"
        f"Сумма: {format_money(amount)}\n"
        f"Категория: {category or '-'}\n"
        f"Название: {title}"
    )


@router.message(Command("rules"))
async def cmd_rules(message: Message) -> None:
    rules = list_classification_rules()
    if not rules:
        await message.answer("Правил классификации пока нет.")
        return

    lines = [f"#{item['id']} {item['keyword']} → {item['category']}" for item in rules]
    await message.answer("Правила классификации:\n\n" + "\n".join(lines))


@router.message(Command("rule_add"))
async def cmd_rule_add(message: Message) -> None:
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3:
        await message.answer(
            "Укажи категорию и ключевое слово.\n\n"
            "Формат:\n/rule_add <категория> <ключевое слово>\n\n"
            "Пример:\n/rule_add Продукты FixPrice"
        )
        return

    category = parts[1]
    keyword = parts[2]

    try:
        rule_id = add_classification_rule(keyword, category)
    except ValueError as error:
        await message.answer(f"Не удалось добавить правило. Ошибка: {error}")
        return

    if rule_id is None:
        await message.answer(f"Такое правило уже есть: {keyword}")
    else:
        await message.answer(f"Правило добавлено #{rule_id}: {keyword} → {category}")

@router.message(Command("learn"))
async def cmd_learn(message: Message) -> None:
    raw_text = message.text or ""
    payload = raw_text.replace("/learn", "", 1).strip()

    if "=>" not in payload:
        await message.answer(
            "Формат:\n"
            "/learn <ключевое слово> => <категория>\n\n"
            "Примеры:\n"
            "/learn LUKOIL => Автомобиль / бензин\n"
            "/learn SPAR => Продукты\n"
            "/learn RIGLA => Аптеки / медицина"
        )
        return

    keyword, category = [part.strip() for part in payload.split("=>", 1)]

    if not keyword or not category:
        await message.answer(
            "Ключевое слово и категория не должны быть пустыми.\n\n"
            "Пример:\n"
            "/learn LUKOIL => Автомобиль / бензин"
        )
        return

    try:
        rule_id = add_classification_rule(keyword, category)
    except ValueError as error:
        await message.answer(f"Не удалось обучить правило.\n\nОшибка: {error}")
        return

    if rule_id is None:
        await message.answer(f"Такое правило уже есть: {keyword}")
        return

    detected_category = classify_text(keyword)

    await message.answer(
        f"Правило добавлено #{rule_id}\n\n"
        f"{keyword} → {category}\n"
        f"Проверка: {detected_category}"
    )

@router.message(Command("classify"))
async def cmd_classify(message: Message) -> None:
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("Укажи текст операции.\n\nПример:\n/classify Покупка Магнит 1200")
        return

    text = parts[1]
    category = classify_text(text)
    await message.answer(f"Категория: {category}")

@router.message(Command("rules_export"))
async def cmd_rules_export(message: Message) -> None:
    try:
        result = export_classification_rules_to_csv()
    except Exception as error:
        await message.answer(
            f"Не удалось экспортировать правила.\n\nОшибка: {error}"
        )
        return

    await message.answer(
        "Правила экспортированы в CSV.\n\n"
        f"Файл: {result['path']}\n"
        f"Количество правил: {result['exported_count']}"
    )

@router.message(Command("calendar_sync"))
async def cmd_calendar_sync(message: Message) -> None:
    await message.answer(
        "Начинаю синхронизацию с Google Calendar. "
        "При первом запуске на компьютере откроется окно авторизации Google."
    )

    try:
        result = sync_regular_payments_to_calendar()
    except Exception as error:
        logging.exception("Google Calendar sync failed")
        await message.answer("Не удалось синхронизировать Google Calendar.\n\n" f"Ошибка: {error}")
        return

    await message.answer(
        "Google Calendar синхронизирован.\n\n"
        f"Календарь: {result['calendar_name']}\n"
        f"Создано событий: {result['created_count']}"
    )

@router.message(Command("uploads"))
async def cmd_uploads(message: Message) -> None:
    files = list_uploaded_files(limit=10)
    if not files:
        await message.answer("Загруженных PDF пока нет.")
        return

    lines = []
    for item in files:
        size_kb = int(item["size_bytes"]) / 1024
        lines.append(
            f"{item['name']}\n"
            f"   Размер: {size_kb:.1f} KB\n"
            f"   Дата: {item['modified_at']}"
        )

    await message.answer("Последние загруженные PDF:\n\n" + "\n".join(lines))


@router.message(lambda message: message.document is not None)
async def handle_document(message: Message) -> None:
    document = message.document
    if document is None:
        return

    if document.mime_type != "application/pdf" and not (document.file_name or "").lower().endswith(".pdf"):
        await message.answer("Пока принимаю только PDF-файлы.")
        return

    try:
        result = await save_pdf_document(message.bot, document)
    except Exception as error:
        logging.exception("Failed to save PDF document")
        await message.answer(f"Не удалось сохранить PDF.\n\nОшибка: {error}")
        return

    size_kb = int(result["size_bytes"]) / 1024
    await message.answer(
        "PDF сохранён.\n\n"
        f"Файл: {result['original_name']}\n"
        f"Размер: {size_kb:.1f} KB\n"
        f"Путь: {result['path']}\n\n"
        "Разбор операций будет добавлен следующим шагом."
    )

@router.message(Command("pdf_text"))
async def cmd_pdf_text(message: Message) -> None:
    try:
        result = get_latest_pdf_text()
    except Exception as error:
        await message.answer(
            f"Не удалось прочитать PDF.\n\nОшибка: {error}"
        )
        return

    await message.answer(
        f"PDF: {result['file_name']}\n"
        f"Длина текста: {result['full_length']} символов\n\n"
        f"{result['text']}"
    )

@router.message(Command("pdf_preview"))
async def cmd_pdf_preview(message: Message) -> None:
    try:
        preview = build_statement_preview()
    except Exception as error:
        await message.answer(
            f"Не удалось разобрать выписку.\n\nОшибка: {error}"
        )
        return

    category_lines = []
    for category, total in preview["totals_by_category"]:
        category_lines.append(
            f"{category}: {total:,.2f} ₽".replace(",", " ")
        )

    sample_lines = []
    for item in preview["sample_operations"]:
        sample_lines.append(
            f"{item.operation_date} | "
            f"{item.category} | "
            f"{item.amount:,.2f} ₽ | "
            f"{item.description}".replace(",", " ")
        )

    await message.answer(
        f"PDF: {preview['file_name']}\n\n"
        f"Найдено операций: {preview['all_count']}\n"
        f"Расходов: {preview['expense_count']}\n"
        f"Исключено: {preview['excluded_count']}\n"
        f"Сумма расходов: {preview['total_expense']:,.2f} ₽\n\n".replace(",", " ")
        + "Категории:\n"
        + "\n".join(category_lines[:15])
        + "\n\nПервые операции:\n"
        + "\n".join(sample_lines[:10])
    )

@router.message(Command("pdf_uncategorized"))
async def cmd_pdf_uncategorized(message: Message) -> None:
    try:
        pdf_path = get_latest_pdf()
        if pdf_path is None:
            await message.answer("Загруженных PDF пока нет.")
            return

        text = extract_text_from_pdf(pdf_path)
        operations = parse_statement_text(text)
        uncategorized = [
            operation
            for operation in operations
            if operation.is_expense and operation.category == "Прочее"
        ]
    except Exception as error:
        await message.answer(
            f"Не удалось разобрать выписку.\n\nОшибка: {error}"
        )
        return

    if not uncategorized:
        await message.answer("Неклассифицированных расходов нет.")
        return

    lines = []
    for operation in uncategorized[:20]:
        lines.append(
            f"{operation.operation_date} | "
            f"{operation.amount:,.2f} ₽ | "
            f"{operation.description}".replace(",", " ")
        )

    await message.answer(
        f"Неклассифицированные расходы: {len(uncategorized)}\n\n"
        + "\n".join(lines)
    )

@router.message(Command("pdf_import"))
async def cmd_pdf_import(message: Message) -> None:
    try:
        result = import_latest_pdf_expenses()
    except Exception as error:
        await message.answer(
            f"Не удалось импортировать PDF.\n\nОшибка: {error}"
        )
        return

    if result["already_imported"]:
        await message.answer(
            "Эта выписка уже импортирована.\n\n"
            f"Файл: {result['file_name']}"
        )
        return

    total = float(result["total_amount"])

    await message.answer(
        "PDF импортирован.\n\n"
        f"Тип выписки: {result.get('statement_type', 'unknown')}\n"
        f"Файл: {result['file_name']}\n"
        f"Добавлено расходов: {result['imported_count']}\n"
        f"Сумма: {format_money(total)}\n"
        f"Сопоставлено с чеками: {result.get('matched_receipts', 0)}\n"
        f"На проверку: {result.get('receipt_review_count', 0)}"
    )

    warning = build_budget_import_warning_text()
    if warning:
        await message.answer(warning)
        

@router.message(Command("pdf_imports"))
async def cmd_pdf_imports(message: Message) -> None:
    imports = list_import_markers()
    if not imports:
        await message.answer("Импортированных PDF пока нет.")
        return

    lines = []
    for item in imports[:10]:
        total = float(item["total_amount"])
        lines.append(
            f"{item['file']}\n"
            f"   Операций: {item['imported_count']}; "
            f"Сумма: {total:,.2f} ₽".replace(",", " ")
        )

    await message.answer("Импортированные PDF:\n\n" + "\n".join(lines))


@router.message(Command("pdf_rollback_last"))
async def cmd_pdf_rollback_last(message: Message) -> None:
    try:
        result = rollback_latest_pdf_import()
    except Exception as error:
        await message.answer(
            f"Не удалось откатить импорт.\n\nОшибка: {error}"
        )
        return

    if not result["rolled_back"]:
        await message.answer("Импортированных PDF для отката нет.")
        return

    await message.answer(
        "Последний импорт PDF откачен.\n\n"
        f"Файл: {result['file_name']}\n"
        f"Удалено операций: {result['deleted_count']}"
    )

@router.message(Command("month_report"))
async def cmd_month_report(message: Message) -> None:
    now = datetime.now()
    parts = (message.text or "").split(maxsplit=1)

    year = now.year
    month = now.month

    if len(parts) == 2:
        try:
            raw_month = parts[1].strip()
            if "." in raw_month:
                month_str, year_str = raw_month.split(".", 1)
                month = int(month_str)
                year = int(year_str)
            else:
                month = int(raw_month)
        except ValueError:
            await message.answer(
                "Формат:\n"
                "/month_report\n"
                "/month_report 05.2026"
            )
            return

    report = get_month_report(year, month)

    category_lines = [
        f"{item['category']}: {format_money(float(item['total']))}"
        for item in report["expenses_by_category"]
    ]
    income_category_lines = [
        f"{item['category']}: {format_money(float(item['total']))}"
        for item in report.get("income_by_category", [])
    ]
    if not income_category_lines:
        income_category_lines.append("Доходов за месяц пока нет.")
    if not category_lines:
        category_lines.append("Расходов за месяц пока нет.")

    source_lines = [
        f"{item['source']}: {format_money(float(item['total']))}"
        for item in report["expenses_by_source"]
    ]
    if not source_lines:
        source_lines.append("Источников пока нет.")

    await message.answer(
        f"Отчёт за {month:02d}.{year}\n\n"
        f"Доходы: {format_money(float(report['income_total']))}\n"
        f"Расходы: {format_money(float(report['expense_total']))}\n"
        f"Баланс: {format_money(float(report['balance']))}\n\n"
        "Доходы по категориям:\n"
        + "\n".join(income_category_lines)
        + "\n\nРасходы по категориям:\n"
        + "\n".join(category_lines)
        + "\n\nИсточники:\n"
        + "\n".join(source_lines)
    )
@router.message(Command("budget_set"))
async def cmd_budget_set(message: Message) -> None:
    parts = (message.text or "").split()

    if len(parts) < 3:
        await message.answer(
            "Пример:\n"
            "/budget_set Продукты 15000"
        )
        return

    try:
        limit = float(parts[-1])
    except ValueError:
        await message.answer("Некорректный лимит.")
        return

    category = " ".join(parts[1:-1])

    if not set_budget_limit(category, limit):
        await message.answer("Категория не найдена.")
        return

    await message.answer(
        f"Лимит установлен.\n\n"
        f"{category}: {format_money(limit)}"
    )
@router.message(Command("budget_limits"))
async def cmd_budget_limits(message: Message) -> None:
        limits = get_budget_limits()

        if not limits:
            await message.answer("Лимиты пока не настроены.")
            return

        lines = [
            f"{item['category']}: {format_money(item['monthly_limit'])}"
            for item in limits
        ]

        await message.answer(
            "Лимиты бюджета:\n\n" + "\n".join(lines)
        )

@router.message(Command("budget_report"))
async def cmd_budget_report(message: Message) -> None:
    now = datetime.now()

    report = get_budget_report(
        now.year,
        now.month,
    )

    if not report:
        await message.answer(
            "Лимиты пока не настроены."
        )
        return

    total_limit = 0.0
    total_actual = 0.0

    lines = []

    for item in report:
        limit = float(item["limit"])
        actual = float(item["actual"])
        delta = float(item["delta"])
        percent = float(item["percent"])

        total_limit += limit
        total_actual += actual

        status = "🟢"

        if percent >= 100:
            status = "🔴"
        elif percent >= 80:
            status = "🟡"

        if delta > 0:
            delta_text = f"Перерасход: {format_money(delta)}"
        else:
            delta_text = f"Остаток бюджета: {format_money(abs(delta))}"

        lines.append(
            f"{status} {item['category']}\n"
            f"Лимит: {format_money(limit)}\n"
            f"Факт: {format_money(actual)}\n"
            f"Использовано: {percent}%\n"
            f"{delta_text}"
        )

    total_delta = total_actual - total_limit

    if total_delta > 0:
        total_delta_text = f"Общий перерасход: {format_money(total_delta)}"
    else:
        total_delta_text = f"Общий остаток бюджета: {format_money(abs(total_delta))}"

    await message.answer(
        f"План: {format_money(total_limit)}\n"
        f"Факт: {format_money(total_actual)}\n"
        f"{total_delta_text}\n\n"
        + "\n\n".join(lines)
    )

@router.message(Command("check_limits"))
async def cmd_check_limits(message: Message) -> None:
    now = datetime.now()

    items = check_budget_limits(
        now.year,
        now.month,
    )

    if not items:
        await message.answer(
            "Лимиты пока не настроены."
        )
        return

    lines = []

    for item in items:
        icon = "🟢"

        if item["status"] == "red":
            icon = "🔴"
        elif item["status"] == "yellow":
            icon = "🟡"

        lines.append(
            f"{icon} {item['category']}\n"
            f"{item['percent']}% "
            f"({format_money(item['actual'])} из "
            f"{format_money(item['limit'])})"
        )

    await message.answer(
        "Контроль лимитов:\n\n"
        + "\n\n".join(lines)
    )

@router.message(Command("dashboard"))
async def cmd_dashboard(message: Message) -> None:
    dashboard_path = Path("local_dashboard/index.html")

    if not dashboard_path.exists():
        await message.answer(
            "Dashboard не найден.\n\n"
            "Ожидался файл:\n"
            "local_dashboard/index.html"
        )
        return

    await message.answer_document(
        FSInputFile(
            dashboard_path,
            filename="finance_dashboard.html",
        ),
        caption=(
            "Локальный dashboard для анализа CSV.\n\n"
            "Как использовать:\n"
            "1. Скачай этот HTML-файл.\n"
            "2. Открой его в браузере.\n"
            "3. Загрузи CSV из /export_transactions."
        ),
    )

@router.message(Command("receipt_review"))
async def cmd_receipt_review(message: Message) -> None:
    from bot.receipt_importer import review_list
    from bot.config import load_settings
    # Receipt notifications/review are available only to the owner's configured chat.
    if message.chat.id != load_settings().notify_chat_id:
        return
    rows = review_list()
    await message.answer(("Чеки и операции на проверку:\n" + "\n".join(rows))[:3900] if rows else "Чеков на проверку нет.")

@router.message(Command("receipt_review_done"))
async def cmd_receipt_review_done(message: Message) -> None:
    from bot.receipt_importer import mark_review_done
    from bot.config import load_settings
    if message.chat.id != load_settings().notify_chat_id:
        return
    parts=(message.text or "").split(maxsplit=1)
    if len(parts)!=2:
        await message.answer("После ручной сверки: /receipt_review_done <идентификатор>")
        return
    await message.answer("Проверка отмечена завершённой; расходы не изменены." if mark_review_done(parts[1].strip()) else "Открытая проверка не найдена.")


@router.message()
async def log_message(message: Message) -> None:
    user_id = message.from_user.id if message.from_user else None
    chat_id = message.chat.id
    text = message.text or ""

    logging.info("Incoming message: user_id=%s chat_id=%s text=%r", user_id, chat_id, text)
