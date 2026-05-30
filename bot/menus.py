from __future__ import annotations

from aiogram import Router, F
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.filters import Command

router = Router()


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
        "Отправь PDF-выписку файлом в этот чат.\n\n"
        "Команды:\n"
        "/uploads — последние загруженные PDF\n"
        "/pdf_text — извлечь текст из последнего PDF\n"
        "/pdf_preview — черновой разбор последнего PDF\n"
        "/pdf_uncategorized — неклассифицированные расходы\n"
        "/pdf_import — импорт расходов в базу\n"
        "/pdf_imports — импортированные выписки\n"
        "/pdf_rollback_last — откатить последний импорт",
        reply_markup=back_keyboard(),
    )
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
