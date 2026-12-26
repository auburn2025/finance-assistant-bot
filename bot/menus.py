from __future__ import annotations

from datetime import datetime
import re

from pathlib import Path

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, FSInputFile
from bot.bank_statement_parser import build_statement_preview, parse_statement_text
from bot.calendar_service import sync_regular_payments_to_calendar
from bot.config import load_settings
from bot.database import (
    get_db_status,
    get_report,
    get_month_report,
    get_budget_limits,
    get_budget_report,
    list_categories,
    list_classification_rules,
    list_recent_transactions,
    export_classification_rules_to_csv,
    list_regular_payments,
    list_upcoming_regular_payments,
    check_budget_limits,   
    create_database_backup,
    mark_regular_paid,
    mark_regular_unpaid,

)
from bot.export_service import export_transactions_csv
from bot.file_storage import list_uploaded_files
from bot.pdf_parser import extract_text_from_pdf, get_latest_pdf
from bot.statement_importer import (
    import_latest_pdf_expenses,
    list_import_markers,
    rollback_latest_pdf_import,
)

router = Router()


def format_money(value: float) -> str:
    return f"{value:,.2f}".replace(",", " ").replace(".", ",") + " ₽"


def get_previous_month(year: int, month: int) -> tuple[int, int]:
    if month == 1:
        return year - 1, 12
    return year, month - 1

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

def build_budget_limits_text() -> str:
    limits = get_budget_limits()

    if not limits:
        return "Лимиты пока не настроены."

    lines = [
        f"{item['category']}: {format_money(float(item['monthly_limit']))}"
        for item in limits
    ]

    return "Лимиты бюджета:\n\n" + "\n".join(lines)

def build_check_limits_text(year: int, month: int) -> str:
    items = check_budget_limits(year, month)

    if not items:
        return "Лимиты пока не настроены."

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
            f"({format_money(float(item['actual']))} из "
            f"{format_money(float(item['limit']))})"
        )

    return "Контроль лимитов:\n\n" + "\n\n".join(lines)

def build_upcoming_regular_text(days_ahead: int = 7) -> str:
    payments = list_upcoming_regular_payments(days_ahead)

    if not payments:
        return f"Ближайших платежей на {days_ahead} дней нет."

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

    return (
        f"Ближайшие платежи на {days_ahead} дней:\n\n"
        + "\n\n".join(lines)
    )

def main_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💰 Операции", callback_data="menu:operations")],
            [InlineKeyboardButton(text="📄 Выписки", callback_data="menu:statements")],
            [InlineKeyboardButton(text="📊 Отчёты", callback_data="menu:reports")],
            [InlineKeyboardButton(text="💰 Бюджет", callback_data="menu:budget")],
            [InlineKeyboardButton(text="🔁 Регулярные", callback_data="menu:regular")],
            [InlineKeyboardButton(text="⚙️ Настройки", callback_data="menu:settings")],
            [InlineKeyboardButton(text="🛠 Админ", callback_data="menu:admin")],        
        ]
    )


def back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu:main")]]
    )


def operations_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="➖ Добавить расход", callback_data="op:expense_wizard")],
            [InlineKeyboardButton(text="➕ Добавить доход", callback_data="op:income_wizard")],
            [InlineKeyboardButton(text="🧾 Последние операции", callback_data="op:transactions")],
            [InlineKeyboardButton(text="🗑 Удалить операцию", callback_data="op:delete_help")],            
            [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu:main")],
        ]
    )


def statements_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📥 Последние PDF", callback_data="stmt:uploads"),
                InlineKeyboardButton(text="👁 Предпросмотр", callback_data="stmt:preview"),
            ],
            [InlineKeyboardButton(text="❓ Неклассифицированные", callback_data="stmt:uncategorized")],
            [
                InlineKeyboardButton(text="✅ Импорт", callback_data="stmt:import"),
                InlineKeyboardButton(text="📚 Импорты", callback_data="stmt:imports"),
                
            ],
            [InlineKeyboardButton(text="↩️ Откат", callback_data="stmt:rollback")],
            [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu:main")],
        ]
    )


def reports_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📊 Общий отчёт", callback_data="report:summary")],
            [InlineKeyboardButton(text="📅 Текущий месяц", callback_data="report:month_current")],
            [InlineKeyboardButton(text="📅 Прошлый месяц", callback_data="report:month_previous")],
            [InlineKeyboardButton(text="📤 CSV: все операции", callback_data="export:transactions")],
            [InlineKeyboardButton(text="📤 CSV: текущий месяц", callback_data="export:month_current")],
            [InlineKeyboardButton(text="📥 Скачать dashboard", callback_data="export:dashboard")],
            [InlineKeyboardButton(text="🧾 Последние операции", callback_data="report:transactions")],
            [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu:main")],
        ]
    )

def budget_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💰 План / факт", callback_data="budget:report")],
            [InlineKeyboardButton(text="⚠️ Контроль лимитов", callback_data="budget:limits_check")],
            [InlineKeyboardButton(text="📋 Лимиты бюджета", callback_data="budget:limits")],            
            [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu:main")],
        ]
    )

def regular_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔔 Ближайшие платежи", callback_data="regular:upcoming")],
            [InlineKeyboardButton(text="🔁 Все платежи", callback_data="regular:list")],
            [InlineKeyboardButton(text="✅ Как отметить", callback_data="regular:paid_help")],
            [InlineKeyboardButton(text="↩️ Как снять отметку", callback_data="regular:unpaid_help")],
            [InlineKeyboardButton(text="➕ Как добавить платёж", callback_data="regular:add_help")],
            [InlineKeyboardButton(text="📅 Синхронизация календаря", callback_data="regular:calendar_sync")],
            [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu:main")],
        ]
    )


def settings_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📂 Категории", callback_data="settings:categories")],
            [InlineKeyboardButton(text="⚙️ Настроить лимит", callback_data="budget:set_limit")],
            [InlineKeyboardButton(text="🧠 Правила", callback_data="settings:rules")],
            [InlineKeyboardButton(text="💾 Экспорт правил в CSV", callback_data="settings:rules_export")],
            [InlineKeyboardButton(text="➕ Как добавить категорию", callback_data="settings:category_help")],
            [InlineKeyboardButton(text="➕ Как добавить правило", callback_data="settings:rule_help")],
            [InlineKeyboardButton(text="🧪 Проверка классификации", callback_data="settings:classify_help")],
            [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu:main")],
                       
        ]
    )


def admin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🗄 База", callback_data="admin:db")],
            [InlineKeyboardButton(text="💾 Backup", callback_data="admin:backup")],
            [InlineKeyboardButton(text="🏓 Ping", callback_data="admin:ping")],
            [InlineKeyboardButton(text="📅 Calendar sync", callback_data="admin:calendar_sync")],
            [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu:main")],
        ]
    )

def build_month_report_text(year: int, month: int) -> str:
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

    return (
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

def build_budget_report_text(year: int, month: int) -> str:
    report = get_budget_report(year, month)

    if not report:
        return "Лимиты пока не настроены."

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

    return (
        f"План / факт за {month:02d}.{year}\n\n"
        f"План: {format_money(total_limit)}\n"
        f"Факт: {format_money(total_actual)}\n"
        f"{total_delta_text}\n\n"
        + "\n\n".join(lines)
    )

@router.message(Command("main"))
async def cmd_main(message: Message) -> None:
    await message.answer("Главное меню:", reply_markup=main_menu_keyboard())


@router.callback_query(F.data == "menu:main")
async def cb_main(callback: CallbackQuery) -> None:
    await callback.message.edit_text("Главное меню:", reply_markup=main_menu_keyboard())
    await callback.answer()


@router.callback_query(F.data == "menu:operations")
async def cb_operations(callback: CallbackQuery) -> None:
    await callback.message.edit_text("💰 Операции", reply_markup=operations_keyboard())
    await callback.answer()


@router.callback_query(F.data == "op:transactions")
async def cb_op_transactions(callback: CallbackQuery) -> None:
    transactions = list_recent_transactions(limit=10)
    if not transactions:
        text = "Операций пока нет."
    else:
        lines = []
        for item in transactions:
            sign = "-" if item["type"] == "expense" else "+"
            lines.append(
                f"#{item['id']} {sign}{format_money(float(item['amount']))} "
                f"{item['category']} — {item['comment'] or '-'}"
            )
        text = "Последние операции:\n\n" + "\n".join(lines)
    await callback.message.edit_text(text[:3900], reply_markup=operations_keyboard())
    await callback.answer()


@router.callback_query(F.data == "op:expense_help")
async def cb_op_expense_help(callback: CallbackQuery) -> None:
    await callback.message.edit_text(
        "Добавить расход:\n\n"
        "/expense <сумма> <категория> <комментарий>\n\n"
        "Пример:\n/expense 1500 Продукты Магнит",
        reply_markup=operations_keyboard(),
    )
    await callback.answer()

@router.callback_query(F.data == "op:delete_help")
async def cb_op_delete_help(callback: CallbackQuery) -> None:
    await callback.message.edit_text(
        "Удалить операцию:\n\n"
        "/transaction_delete <id>\n\n"
        "Пример:\n"
        "/transaction_delete 174\n\n"
        "ID операции можно посмотреть в разделе:\n"
        "🧾 Последние операции",
        reply_markup=operations_keyboard(),
    )
    await callback.answer()

@router.callback_query(F.data == "op:income_help")
async def cb_op_income_help(callback: CallbackQuery) -> None:
    await callback.message.edit_text(
        "Добавить доход:\n\n"
        "/income <сумма> <категория> <комментарий>\n\n"
        "Пример:\n/income 124200 Прочее Зарплата",
        reply_markup=operations_keyboard(),
    )
    await callback.answer()


@router.callback_query(F.data == "menu:statements")
async def cb_statements(callback: CallbackQuery) -> None:
    await callback.message.edit_text(
        "📄 Выписки\n\nОтправь PDF-выписку файлом в этот чат.\nПосле загрузки используй кнопки ниже.",
        reply_markup=statements_keyboard(),
    )
    await callback.answer()


@router.callback_query(F.data == "stmt:uploads")
async def cb_statement_uploads(callback: CallbackQuery) -> None:
    files = list_uploaded_files(limit=10)
    if not files:
        text = "Загруженных PDF пока нет."
    else:
        lines = []
        for item in files:
            size_kb = int(item["size_bytes"]) / 1024
            lines.append(f"{item['name']}\n   Размер: {size_kb:.1f} KB\n   Дата: {item['modified_at']}")
        text = "Последние загруженные PDF:\n\n" + "\n".join(lines)
    await callback.message.edit_text(text[:3900], reply_markup=statements_keyboard())
    await callback.answer()


@router.callback_query(F.data == "stmt:preview")
async def cb_statement_preview(callback: CallbackQuery) -> None:
    try:
        preview = build_statement_preview()
    except Exception as error:
        await callback.message.edit_text(f"Не удалось разобрать выписку.\n\nОшибка: {error}", reply_markup=statements_keyboard())
        await callback.answer()
        return

    category_lines = [f"{category}: {format_money(float(total))}" for category, total in preview["totals_by_category"][:15]]
    sample_lines = [
        f"{item.operation_date} | {item.category} | {format_money(float(item.amount))} | {item.description}"
        for item in preview["sample_operations"][:8]
    ]
    text = (
        f"PDF: {preview['file_name']}\n\n"
        f"Найдено операций: {preview['all_count']}\n"
        f"Расходов: {preview['expense_count']}\n"
        f"Исключено: {preview['excluded_count']}\n"
        f"Сумма расходов: {format_money(float(preview['total_expense']))}\n\n"
        "Категории:\n" + "\n".join(category_lines) + "\n\nПервые операции:\n" + "\n".join(sample_lines)
    )
    await callback.message.edit_text(text[:3900], reply_markup=statements_keyboard())
    await callback.answer()


@router.callback_query(F.data == "stmt:uncategorized")
async def cb_statement_uncategorized(callback: CallbackQuery) -> None:
    try:
        pdf_path = get_latest_pdf()
        if pdf_path is None:
            await callback.message.edit_text("Загруженных PDF пока нет.", reply_markup=statements_keyboard())
            await callback.answer()
            return
        text_raw = extract_text_from_pdf(pdf_path)
        operations = parse_statement_text(text_raw)
        uncategorized = [op for op in operations if op.is_expense and op.category == "Прочее"]
    except Exception as error:
        await callback.message.edit_text(f"Не удалось разобрать выписку.\n\nОшибка: {error}", reply_markup=statements_keyboard())
        await callback.answer()
        return

    if not uncategorized:
        text = "Неклассифицированных расходов нет."
    else:
        lines = [f"{op.operation_date} | {format_money(float(op.amount))} | {op.description}" for op in uncategorized[:20]]
        text = f"Неклассифицированные расходы: {len(uncategorized)}\n\n" + "\n".join(lines)
    await callback.message.edit_text(text[:3900], reply_markup=statements_keyboard())
    await callback.answer()


@router.callback_query(F.data == "stmt:import")
async def cb_statement_import(callback: CallbackQuery) -> None:
    try:
        result = import_latest_pdf_expenses()
    except Exception as error:
        await callback.message.edit_text(f"Не удалось импортировать PDF.\n\nОшибка: {error}", reply_markup=statements_keyboard())
        await callback.answer()
        return

    if result["already_imported"]:
        text = f"Эта выписка уже импортирована.\n\nФайл: {result['file_name']}"
    else:
        text = (
            "PDF импортирован.\n\n"
            f"Тип выписки: {result.get('statement_type', 'unknown')}\n"
            f"Файл: {result['file_name']}\n"
            f"Добавлено расходов: {result['imported_count']}\n"
            f"Сумма: {format_money(float(result['total_amount']))}\n"
            f"Сопоставлено с чеками: {result.get('matched_receipts', 0)}\n"
            f"Сопоставлено с регулярными платежами: {result.get('matched_regular_payments', 0)}\n"
            f"На проверку: {result.get('receipt_review_count', 0)}"
        )

        warning = build_budget_import_warning_text()
        if warning:
            text += "\n\n" + warning
    await callback.message.edit_text(text, reply_markup=statements_keyboard())
    await callback.answer()


@router.callback_query(F.data == "stmt:imports")
async def cb_statement_imports(callback: CallbackQuery) -> None:
    imports = list_import_markers()
    if not imports:
        text = "Импортированных PDF пока нет."
    else:
        lines = []
        for item in imports[:10]:
            total = float(item["total_amount"])
            lines.append(
                f"{item['file']}\n"
                f"   Тип: {item.get('statement_type', 'unknown')}\n"
                f"   Операций: {item['imported_count']}; Сумма: {format_money(total)}"
            )
        text = "Импортированные PDF:\n\n" + "\n".join(lines)

    await callback.message.edit_text(text[:3900], reply_markup=statements_keyboard())
    await callback.answer()


@router.callback_query(F.data == "stmt:rollback")
async def cb_statement_rollback(callback: CallbackQuery) -> None:
    try:
        result = rollback_latest_pdf_import()
    except Exception as error:
        await callback.message.edit_text(f"Не удалось откатить импорт.\n\nОшибка: {error}", reply_markup=statements_keyboard())
        await callback.answer()
        return

    if not result["rolled_back"]:
        text = "Импортированных PDF для отката нет."
    else:
        text = f"Последний импорт PDF откачен.\n\nФайл: {result['file_name']}\nУдалено операций: {result['deleted_count']}"
    await callback.message.edit_text(text, reply_markup=statements_keyboard())
    await callback.answer()


@router.callback_query(F.data == "menu:reports")
async def cb_reports(callback: CallbackQuery) -> None:
    await callback.message.edit_text("📊 Отчёты", reply_markup=reports_keyboard())
    await callback.answer()

@router.callback_query(F.data == "menu:budget")
async def cb_budget(callback: CallbackQuery) -> None:
    await callback.message.edit_text("💰 Бюджет", reply_markup=budget_keyboard())
    await callback.answer()

@router.callback_query(F.data == "report:summary")
async def cb_report_summary(callback: CallbackQuery) -> None:
    report = get_report()
    category_lines = [f"{item['category']}: {format_money(float(item['total']))}" for item in report["expenses_by_category"]]
    if not category_lines:
        category_lines.append("Расходов пока нет.")
    text = (
        "Отчёт по бюджету:\n\n"
        f"Доходы: {format_money(float(report['income_total']))}\n"
        f"Расходы: {format_money(float(report['expense_total']))}\n"
        f"Баланс: {format_money(float(report['balance']))}\n\n"
        "Расходы по категориям:\n" + "\n".join(category_lines)
    )
    await callback.message.edit_text(text[:3900], reply_markup=reports_keyboard())
    await callback.answer()

@router.callback_query(F.data == "report:month_current")
async def cb_report_month_current(callback: CallbackQuery) -> None:
    now = datetime.now()
    text = build_month_report_text(now.year, now.month)
    await callback.message.edit_text(text[:3900], reply_markup=reports_keyboard())
    await callback.answer()

@router.callback_query(F.data == "report:budget")
async def cb_report_budget(callback: CallbackQuery) -> None:
    now = datetime.now()
    text = build_budget_report_text(now.year, now.month)
    await callback.message.edit_text(text[:3900], reply_markup=reports_keyboard())
    await callback.answer()


@router.callback_query(F.data == "report:limits")
async def cb_report_limits(callback: CallbackQuery) -> None:
    text = build_budget_limits_text()
    await callback.message.edit_text(text[:3900], reply_markup=reports_keyboard())
    await callback.answer()


@router.callback_query(F.data == "report:limits_check")
async def cb_report_limits_check(callback: CallbackQuery) -> None:
    now = datetime.now()
    text = build_check_limits_text(now.year, now.month)
    await callback.message.edit_text(text[:3900], reply_markup=reports_keyboard())
    await callback.answer()

@router.callback_query(F.data == "report:month_previous")
async def cb_report_month_previous(callback: CallbackQuery) -> None:
    now = datetime.now()
    year, month = get_previous_month(now.year, now.month)
    text = build_month_report_text(year, month)
    await callback.message.edit_text(text[:3900], reply_markup=reports_keyboard())
    await callback.answer()

@router.callback_query(F.data == "report:transactions")
async def cb_report_transactions(callback: CallbackQuery) -> None:
    transactions = list_recent_transactions(limit=10)
    if not transactions:
        text = "Операций пока нет."
    else:
        lines = []
        for item in transactions:
            sign = "-" if item["type"] == "expense" else "+"
            lines.append(f"#{item['id']} {sign}{format_money(float(item['amount']))} {item['category']} — {item['comment'] or '-'}")
        text = "Последние операции:\n\n" + "\n".join(lines)
    await callback.message.edit_text(text[:3900], reply_markup=reports_keyboard())
    await callback.answer()


@router.callback_query(F.data == "export:transactions")
async def cb_export_transactions(callback: CallbackQuery) -> None:
    result = export_transactions_csv()
    path = Path(result["path"])

    try:
        await callback.message.answer_document(
            FSInputFile(
                path,
                filename=result["file_name"],
            ),
            caption=f"Экспорт всех операций: {result['rows_count']} строк.",
        )
    finally:
        path.unlink(missing_ok=True)

    await callback.answer()


@router.callback_query(F.data == "export:month_current")
async def cb_export_month_current(callback: CallbackQuery) -> None:
    now = datetime.now()
    result = export_transactions_csv(year=now.year, month=now.month)
    path = Path(result["path"])

    try:
        await callback.message.answer_document(
            FSInputFile(
                path,
                filename=result["file_name"],
            ),
            caption=(
                f"Экспорт операций за {now.month:02d}.{now.year}: "
                f"{result['rows_count']} строк."
            ),
        )
    finally:
        path.unlink(missing_ok=True)

    await callback.answer()

@router.callback_query(F.data == "export:dashboard")
async def cb_export_dashboard(callback: CallbackQuery) -> None:
    dashboard_path = Path("local_dashboard/index.html")

    if not dashboard_path.exists():
        await callback.message.answer(
            "Dashboard не найден.\n\n"
            "Ожидался файл:\n"
            "local_dashboard/index.html"
        )
        await callback.answer()
        return

    await callback.message.answer_document(
        FSInputFile(
            dashboard_path,
            filename="finance_dashboard.html",
        ),
        caption=(
            "Локальный dashboard для анализа CSV.\n\n"
            "Скачай HTML-файл, открой в браузере и загрузи CSV из экспорта."
        ),
    )
    await callback.answer()

@router.callback_query(F.data == "budget:report")
async def cb_budget_report(callback: CallbackQuery) -> None:
    now = datetime.now()
    text = build_budget_report_text(now.year, now.month)
    await callback.message.edit_text(text[:3900], reply_markup=budget_keyboard())
    await callback.answer()


@router.callback_query(F.data == "budget:limits")
async def cb_budget_limits(callback: CallbackQuery) -> None:
    text = build_budget_limits_text()
    await callback.message.edit_text(text[:3900], reply_markup=budget_keyboard())
    await callback.answer()


@router.callback_query(F.data == "budget:limits_check")
async def cb_budget_limits_check(callback: CallbackQuery) -> None:
    now = datetime.now()
    text = build_check_limits_text(now.year, now.month)
    await callback.message.edit_text(text[:3900], reply_markup=budget_keyboard())
    await callback.answer()

@router.callback_query(F.data == "menu:regular")
async def cb_regular(callback: CallbackQuery) -> None:
    await callback.message.edit_text("🔁 Регулярные платежи", reply_markup=regular_keyboard())
    await callback.answer()

@router.callback_query(F.data == "regular:upcoming")
async def cb_regular_upcoming(callback: CallbackQuery) -> None:
    text = build_upcoming_regular_text(7)
    await callback.message.edit_text(text[:3900], reply_markup=regular_keyboard())
    await callback.answer()


@router.callback_query(F.data == "regular:list")
async def cb_regular_list(callback: CallbackQuery) -> None:
    payments = list_regular_payments()
    if not payments:
        text = "Регулярных платежей пока нет."
    else:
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
        text = "Регулярные платежи:\n\n" + "\n".join(lines)
    await callback.message.edit_text(text[:3900], reply_markup=regular_keyboard())
    await callback.answer()

def regular_callback_period(callback):
    if not isinstance(callback.message,Message) or callback.message.chat.id!=load_settings().notify_chat_id:
        raise ValueError("Недоступно в этом чате")
    parts=callback.data.split(":")
    payment_id=int(parts[1])
    if len(parts)==3:
        period=parts[2]
        if datetime.strptime(period,"%Y-%m").strftime("%Y-%m")!=period:raise ValueError("Некорректный период")
    else:
        # Legacy buttons also carry the original due date in the reminder text.
        match=re.search(rf"(?m)^#{payment_id} [^\n]+\nДата: (\d{{2}}\.\d{{2}}\.\d{{4}})",callback.message.text or "")
        if not match:raise ValueError("Обнови список напоминаний")
        period=datetime.strptime(match[1],"%d.%m.%Y").strftime("%Y-%m")
    return payment_id,period


@router.callback_query(F.data.startswith("regular_unpaid:"))
async def cb_regular_unpaid_inline(callback: CallbackQuery) -> None:
    try:
        payment_id,period=regular_callback_period(callback)
        updated=mark_regular_unpaid(payment_id,period)
    except ValueError as exc:
        await callback.answer(str(exc),show_alert=True);return
    if not updated:
        await callback.answer("Платёж не найден",show_alert=True);return
    message=f"Отметка выполнения регулярного платежа #{payment_id} снята."
    if updated=="expense_kept":message+=" Уже учтённый расход сохранён; при повторном подтверждении дубля не будет."
    await callback.message.answer(message)
    await callback.answer("Отметка снята")


@router.callback_query(F.data == "regular:paid_help")
async def cb_regular_paid_help(callback: CallbackQuery) -> None:
    await callback.message.edit_text("Отметить платёж выполненным:\n\n/regular_paid <id>\n\nПример:\n/regular_paid 6", reply_markup=regular_keyboard())
    await callback.answer()

@router.callback_query(F.data == "regular:unpaid_help")
async def cb_regular_unpaid_help(callback: CallbackQuery) -> None:
    await callback.message.edit_text(
        "Снять отметку выполнения регулярного платежа:\n\n"
        "/regular_unpaid <id>\n\n"
        "Пример:\n"
        "/regular_unpaid 1\n\n"
        "ID платежа можно посмотреть в разделе:\n"
        "🔁 Все платежи",
        reply_markup=regular_keyboard(),
    )
    await callback.answer()

@router.callback_query(F.data == "regular:add_help")
async def cb_regular_add_help(callback: CallbackQuery) -> None:
    await callback.message.edit_text(
        "Добавить регулярный платёж:\n\n"
        "/regular_add <день> <сумма|- > <категория|- > <название>\n\n"
        "Пример:\n/regular_add 15 500 Интернет Оплата хостинга",
        reply_markup=regular_keyboard(),
    )
    await callback.answer()




@router.callback_query(F.data == "regular:calendar_sync")
async def cb_regular_calendar_sync(callback: CallbackQuery) -> None:
    try:
        result = sync_regular_payments_to_calendar()
        text = f"Google Calendar синхронизирован.\n\nКалендарь: {result['calendar_name']}\nСоздано событий: {result['created_count']}"
    except Exception as error:
        text = f"Не удалось синхронизировать Google Calendar.\n\nОшибка: {error}"
    await callback.message.edit_text(text[:3900], reply_markup=regular_keyboard())
    await callback.answer()

@router.callback_query(F.data.startswith("regular_paid:"))
async def cb_regular_paid_inline(callback: CallbackQuery) -> None:
    try:
        payment_id,period=regular_callback_period(callback)
        updated=mark_regular_paid(payment_id,period)
    except ValueError as exc:
        await callback.answer(str(exc),show_alert=True);return
    if not updated:
        await callback.answer("Платёж не найден",show_alert=True);return
    message=f"Регулярный платёж #{payment_id} отмечен выполненным."
    if updated=="created":message+=" Расход добавлен."
    elif updated=="existing":message+=" Расход уже учтён; дубль не создан."
    await callback.message.answer(message)
    await callback.answer("Отмечено")


@router.callback_query(F.data == "menu:settings")
async def cb_settings(callback: CallbackQuery) -> None:
    await callback.message.edit_text("⚙️ Настройки", reply_markup=settings_keyboard())
    await callback.answer()


@router.callback_query(F.data == "settings:categories")
async def cb_settings_categories(callback: CallbackQuery) -> None:
    categories = list_categories()
    lines = [f"{index}. {name}" for index, name in enumerate(categories, start=1)]
    await callback.message.edit_text("Категории бюджета:\n\n" + "\n".join(lines), reply_markup=settings_keyboard())
    await callback.answer()


@router.callback_query(F.data == "settings:rules")
async def cb_settings_rules(callback: CallbackQuery) -> None:
    rules = list_classification_rules()
    if not rules:
        text = "Правил классификации пока нет."
    else:
        lines = [f"#{item['id']} {item['keyword']} → {item['category']}" for item in rules[:80]]
        text = "Правила классификации:\n\n" + "\n".join(lines)
        if len(rules) > 80:
            text += f"\n\nПоказано 80 из {len(rules)}. Полный список: /rules"
    await callback.message.edit_text(text[:3900], reply_markup=settings_keyboard())
    await callback.answer()

@router.callback_query(F.data == "settings:rules_export")
async def cb_settings_rules_export(callback: CallbackQuery) -> None:
    try:
        result = export_classification_rules_to_csv()
        text = (
            "Правила экспортированы в CSV.\n\n"
            f"Файл: {result['path']}\n"
            f"Количество правил: {result['exported_count']}"
        )
    except Exception as error:
        text = f"Не удалось экспортировать правила.\n\nОшибка: {error}"

    await callback.message.edit_text(text, reply_markup=settings_keyboard())
    await callback.answer()


@router.callback_query(F.data == "settings:category_help")
async def cb_settings_category_help(callback: CallbackQuery) -> None:
    await callback.message.edit_text("Добавить категорию:\n\n/category_add <название>\n\nПример:\n/category_add Страховки", reply_markup=settings_keyboard())
    await callback.answer()


@router.callback_query(F.data == "settings:rule_help")
async def cb_settings_rule_help(callback: CallbackQuery) -> None:
    await callback.message.edit_text("Добавить правило:\n\n/rule_add <категория> <ключевое слово>\n\nПример:\n/rule_add Продукты FixPrice", reply_markup=settings_keyboard())
    await callback.answer()


@router.callback_query(F.data == "settings:classify_help")
async def cb_settings_classify_help(callback: CallbackQuery) -> None:
    await callback.message.edit_text("Проверить классификацию:\n\n/classify <текст>\n\nПример:\n/classify LUKOIL AZS 1500", reply_markup=settings_keyboard())
    await callback.answer()


@router.callback_query(F.data == "menu:admin")
async def cb_admin(callback: CallbackQuery) -> None:
    await callback.message.edit_text("🛠 Админ", reply_markup=admin_keyboard())
    await callback.answer()


@router.callback_query(F.data == "admin:db")
async def cb_admin_db(callback: CallbackQuery) -> None:
    status = get_db_status()
    text = (
        "SQLite подключена\n\n"
        f"Schema: {status['schema_version']}\n"
        f"Categories: {status['category_count']}\n"
        f"Transactions: {status['transaction_count']}\n"
        f"Regular: {status['regular_count']}\n"
        f"Rules: {status['rules_count']}\n"
        f"Path: {status['path']}"
    )
    await callback.message.edit_text(text, reply_markup=admin_keyboard())
    await callback.answer()

@router.callback_query(F.data == "admin:backup")
async def cb_admin_backup(callback: CallbackQuery) -> None:
    try:
        result = create_database_backup()
        size_kb = int(result["size_bytes"]) / 1024
        text = (
            "База данных сохранена в backup.\n\n"
            f"Файл: {result['file_name']}\n"
            f"Путь: {result['path']}\n"
            f"Размер: {size_kb:.1f} KB\n"
            f"Дата: {result['created_at']}"
            f"\n\nИспользуй этот файл для восстановления базы при необходимости."
            f"\n\nВнимание: backup сохраняется в папке бота. Рекомендуется периодически копировать его в другое место для сохранности."
            f"\n\nАвтоматические backup не создаются, поэтому важно не забывать делать их вручную при значительных изменениях в базе данных."
            f"\n\nЕсли нужно восстановить базу из backup, замени текущий файл базы на этот backup-файл и перезапусти бота."            
        )
    except Exception as error:
        text = f"Не удалось создать backup базы данных.\n\nОшибка: {error}"
    await callback.message.edit_text(text, reply_markup=admin_keyboard())
    await callback.answer()


@router.callback_query(F.data == "admin:ping")
async def cb_admin_ping(callback: CallbackQuery) -> None:
    await callback.message.edit_text("pong", reply_markup=admin_keyboard())
    await callback.answer()


@router.callback_query(F.data == "admin:calendar_sync")
async def cb_admin_calendar_sync(callback: CallbackQuery) -> None:
    try:
        result = sync_regular_payments_to_calendar()
        text = f"Google Calendar синхронизирован.\n\nКалендарь: {result['calendar_name']}\nСоздано событий: {result['created_count']}"
    except Exception as error:
        text = f"Не удалось синхронизировать Google Calendar.\n\nОшибка: {error}"
    await callback.message.edit_text(text[:3900], reply_markup=admin_keyboard())
    await callback.answer()
