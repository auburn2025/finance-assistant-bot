from __future__ import annotations

from datetime import datetime

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.database import add_transaction, check_budget_limits, list_categories

router = Router()


class ExpenseWizard(StatesGroup):
    waiting_for_amount = State()
    waiting_for_category = State()
    waiting_for_comment = State()


def format_money(value: float | None) -> str:
    if value is None:
        return "без суммы"
    return f"{value:,.2f}".replace(",", " ").replace(".", ",") + " ₽"


def parse_amount(raw_value: str) -> float:
    normalized = raw_value.replace(",", ".").replace("_", "").strip()
    amount = float(normalized)
    if amount <= 0:
        raise ValueError("Amount must be positive")
    return amount


def build_category_keyboard() -> InlineKeyboardMarkup:
    categories = list_categories()
    rows: list[list[InlineKeyboardButton]] = []

    for index, category in enumerate(categories):
        rows.append(
            [
                InlineKeyboardButton(
                    text=category,
                    callback_data=f"expense_category:{index}",
                )
            ]
        )

    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="expense_cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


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


@router.message(Command("expense_wizard"))
async def cmd_expense_wizard(message: Message, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(ExpenseWizard.waiting_for_amount)
    await message.answer(
        "Добавление расхода.\n\n"
        "Введи сумму.\n"
        "Пример: 750"
    )


@router.message(ExpenseWizard.waiting_for_amount)
async def expense_wizard_amount(message: Message, state: FSMContext) -> None:
    try:
        amount = parse_amount(message.text or "")
    except ValueError:
        await message.answer(
            "Некорректная сумма.\n\n"
            "Введи число, например: 750"
        )
        return

    await state.update_data(amount=amount)
    await state.set_state(ExpenseWizard.waiting_for_category)
    await message.answer(
        f"Сумма: {format_money(amount)}\n\n"
        "Выбери категорию:",
        reply_markup=build_category_keyboard(),
    )


@router.callback_query(ExpenseWizard.waiting_for_category, F.data.startswith("expense_category:"))
async def expense_wizard_category(callback: CallbackQuery, state: FSMContext) -> None:
    raw_index = callback.data.split(":", 1)[1]

    try:
        category_index = int(raw_index)
        categories = list_categories()
        category = categories[category_index]
    except (ValueError, IndexError):
        await callback.answer("Категория не найдена", show_alert=True)
        return

    await state.update_data(category=category)
    await state.set_state(ExpenseWizard.waiting_for_comment)
    await callback.message.edit_text(
        f"Категория: {category}\n\n"
        "Введи комментарий или '-' без комментария."
    )
    await callback.answer()


@router.callback_query(ExpenseWizard.waiting_for_category, F.data == "expense_cancel")
async def expense_wizard_cancel_from_category(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.message.edit_text("Добавление расхода отменено.")
    await callback.answer()


@router.message(ExpenseWizard.waiting_for_comment)
async def expense_wizard_comment(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    await state.clear()

    amount = float(data["amount"])
    category = str(data["category"])
    raw_comment = (message.text or "").strip()
    comment = None if raw_comment in ("", "-") else raw_comment

    try:
        transaction_id = add_transaction("expense", amount, category, comment)
    except ValueError as error:
        await message.answer(f"Не удалось добавить расход.\n\nОшибка: {error}")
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
