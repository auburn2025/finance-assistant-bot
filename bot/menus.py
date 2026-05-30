from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.bank_statement_parser import build_statement_preview, parse_statement_text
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


def main_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💰 Операции", callback_data="menu:operations")],
            [InlineKeyboardButton(text="📄 Выписки", callback_data="menu:statements")],
            [InlineKeyboardButton(text="📊 Отчёты", callback_data="menu:reports")],
            [InlineKeyboardButton(text="🔁 Регулярные", callback_data="menu:regular")],
            [InlineKeyboardButton(text="⚙️ Настройки", callback_data="menu:settings")],
            [InlineKeyboardButton(text="🛠 Админ", callback_data="menu:admin")],
        ]
    )


def back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu:main")]]
    )


def statements_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📥 Последние PDF", callback_data="stmt:uploads"),
                InlineKeyboardButton(text="👁 Предпросмотр", callback_data="stmt:preview"),
            ],
            [
                InlineKeyboardButton(text="❓ Неклассифицированные", callback_data="stmt:uncategorized"),
            ],
            [
                InlineKeyboardButton(text="✅ Импорт", callback_data="stmt:import"),
                InlineKeyboardButton(text="↩️ Откат", callback_data="stmt:rollback"),
            ],
            [
                InlineKeyboardButton(text="📚 Импорты", callback_data="stmt:imports"),
            ],
            [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="menu:main")],
        ]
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
    await callback.message.edit_text(
        "💰 Операции\n\n"
        "Команды:\n"
        "/expense <сумма> <категория> <комментарий> — добавить расход\n"
        "/income <сумма> <категория> <комментарий> — добавить доход\n"
        "/transactions — последние операции\n\n"
        "Примеры:\n"
        "/expense 1500 Продукты Магнит\n"
        "/income 124200 Прочее Зарплата",
        reply_markup=back_keyboard(),
    )
    await callback.answer()


@router.callback_query(F.data == "menu:statements")
async def cb_statements(callback: CallbackQuery) -> None:
    await callback.message.edit_text(
        "📄 Выписки\n\n"
        "Отправь PDF-выписку файлом в этот чат.\n"
        "После загрузки используй кнопки ниже.",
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
            lines.append(
                f"{item['name']}\n"
                f"   Размер: {size_kb:.1f} KB\n"
                f"   Дата: {item['modified_at']}"
            )
        text = "Последние загруженные PDF:\n\n" + "\n".join(lines)

    await callback.message.edit_text(text, reply_markup=statements_keyboard())
    await callback.answer()


@router.callback_query(F.data == "stmt:preview")
async def cb_statement_preview(callback: CallbackQuery) -> None:
    try:
        preview = build_statement_preview()
    except Exception as error:
        await callback.message.edit_text(
            f"Не удалось разобрать выписку.\n\nОшибка: {error}",
            reply_markup=statements_keyboard(),
        )
        await callback.answer()
        return

    category_lines = [
        f"{category}: {format_money(float(total))}"
        for category, total in preview["totals_by_category"][:15]
    ]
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
        "Категории:\n"
        + "\n".join(category_lines)
        + "\n\nПервые операции:\n"
        + "\n".join(sample_lines)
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

        text = extract_text_from_pdf(pdf_path)
        operations = parse_statement_text(text)
        uncategorized = [
            operation
            for operation in operations
            if operation.is_expense and operation.category == "Прочее"
        ]
    except Exception as error:
        await callback.message.edit_text(
            f"Не удалось разобрать выписку.\n\nОшибка: {error}",
            reply_markup=statements_keyboard(),
        )
        await callback.answer()
        return

    if not uncategorized:
        text = "Неклассифицированных расходов нет."
    else:
        lines = [
            f"{operation.operation_date} | {format_money(float(operation.amount))} | {operation.description}"
            for operation in uncategorized[:20]
        ]
        text = f"Неклассифицированные расходы: {len(uncategorized)}\n\n" + "\n".join(lines)

    await callback.message.edit_text(text[:3900], reply_markup=statements_keyboard())
    await callback.answer()


@router.callback_query(F.data == "stmt:import")
async def cb_statement_import(callback: CallbackQuery) -> None:
    try:
        result = import_latest_pdf_expenses()
    except Exception as error:
        await callback.message.edit_text(
            f"Не удалось импортировать PDF.\n\nОшибка: {error}",
            reply_markup=statements_keyboard(),
        )
        await callback.answer()
        return

    if result["already_imported"]:
        text = f"Эта выписка уже импортирована.\n\nФайл: {result['file_name']}"
    else:
        text = (
            "PDF импортирован.\n\n"
            f"Файл: {result['file_name']}\n"
            f"Добавлено расходов: {result['imported_count']}\n"
            f"Сумма: {format_money(float(result['total_amount']))}"
        )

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
                f"   Операций: {item['imported_count']}; Сумма: {format_money(total)}"
            )
        text = "Импортированные PDF:\n\n" + "\n".join(lines)

    await callback.message.edit_text(text, reply_markup=statements_keyboard())
    await callback.answer()


@router.callback_query(F.data == "stmt:rollback")
async def cb_statement_rollback(callback: CallbackQuery) -> None:
    try:
        result = rollback_latest_pdf_import()
    except Exception as error:
        await callback.message.edit_text(
            f"Не удалось откатить импорт.\n\nОшибка: {error}",
            reply_markup=statements_keyboard(),
        )
        await callback.answer()
        return

    if not result["rolled_back"]:
        text = "Импортированных PDF для отката нет."
    else:
        text = (
            "Последний импорт PDF откачен.\n\n"
            f"Файл: {result['file_name']}\n"
            f"Удалено операций: {result['deleted_count']}"
        )

    await callback.message.edit_text(text, reply_markup=statements_keyboard())
    await callback.answer()


@router.callback_query(F.data == "menu:reports")
async def cb_reports(callback: CallbackQuery) -> None:
    await callback.message.edit_text(
        "📊 Отчёты\n\n"
        "Команды:\n"
        "/report — общий отчёт по доходам и расходам\n"
        "/transactions — последние операции",
        reply_markup=back_keyboard(),
    )
    await callback.answer()


@router.callback_query(F.data == "menu:regular")
async def cb_regular(callback: CallbackQuery) -> None:
    await callback.message.edit_text(
        "🔁 Регулярные платежи\n\n"
        "Команды:\n"
        "/regular — список регулярных платежей\n"
        "/regular_paid <id> — отметить выполненным\n"
        "/regular_add <день> <сумма|- > <категория|- > <название> — добавить платёж\n"
        "/calendar_sync — синхронизировать с Google Calendar",
        reply_markup=back_keyboard(),
    )
    await callback.answer()


@router.callback_query(F.data == "menu:settings")
async def cb_settings(callback: CallbackQuery) -> None:
    await callback.message.edit_text(
        "⚙️ Настройки\n\n"
        "Команды:\n"
        "/categories — категории бюджета\n"
        "/category_add <название> — добавить категорию\n"
        "/rules — правила классификации\n"
        "/rule_add <категория> <ключевое слово> — добавить правило\n"
        "/classify <текст> — проверить классификацию",
        reply_markup=back_keyboard(),
    )
    await callback.answer()


@router.callback_query(F.data == "menu:admin")
async def cb_admin(callback: CallbackQuery) -> None:
    await callback.message.edit_text(
        "🛠 Админ\n\n"
        "Команды:\n"
        "/db — состояние SQLite\n"
        "/ping — проверка связи\n"
        "/help — полный список команд\n"
        "/calendar_sync — синхронизация Google Calendar\n\n"
        "CSV правил: config/classification_rules.csv",
        reply_markup=back_keyboard(),
    )
    await callback.answer()
