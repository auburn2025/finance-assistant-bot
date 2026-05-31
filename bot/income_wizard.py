from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.database import add_transaction, list_categories

router = Router()


class IncomeWizard(StatesGroup):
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
                    callback_data=f"income_category:{index}",
                )
            ]
        )

    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="income_cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(Command("income_wizard"))
async def cmd_income_wizard(message: Message, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(IncomeWizard.waiting_for_amount)
    await message.answer(
        "Добавление дохода.\n\n"
        "Введи сумму.\n"
        "Пример: 124200"
    )


@router.callback_query(F.data == "op:income_wizard")
async def cb_income_wizard(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(IncomeWizard.waiting_for_amount)

    await callback.message.edit_text(
        "Добавление дохода.\n\n"
        "Введи сумму.\n"
        "Пример: 124200"
    )
    await callback.answer()


@router.message(IncomeWizard.waiting_for_amount)
async def income_wizard_amount(message: Message, state: FSMContext) -> None:
    try:
        amount = parse_amount(message.text or "")
    except ValueError:
        await message.answer(
            "Некорректная сумма.\n\n"
            "Введи число, например: 124200"
        )
        return

    await state.update_data(amount=amount)
    await state.set_state(IncomeWizard.waiting_for_category)
    await message.answer(
        f"Сумма: {format_money(amount)}\n\n"
        "Выбери категорию:",
        reply_markup=build_category_keyboard(),
    )


@router.callback_query(IncomeWizard.waiting_for_category, F.data.startswith("income_category:"))
async def income_wizard_category(callback: CallbackQuery, state: FSMContext) -> None:
    raw_index = callback.data.split(":", 1)[1]

    try:
        category_index = int(raw_index)
        categories = list_categories()
        category = categories[category_index]
    except (ValueError, IndexError):
        await callback.answer("Категория не найдена", show_alert=True)
        return

    await state.update_data(category=category)
    await state.set_state(IncomeWizard.waiting_for_comment)
    await callback.message.edit_text(
        f"Категория: {category}\n\n"
        "Введи комментарий или '-' без комментария."
    )
    await callback.answer()


@router.callback_query(F.data == "income_cancel")
async def income_wizard_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.message.edit_text("Добавление дохода отменено.")
    await callback.answer()


@router.message(IncomeWizard.waiting_for_comment)
async def income_wizard_comment(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    await state.clear()

    amount = float(data["amount"])
    category = str(data["category"])
    raw_comment = (message.text or "").strip()
    comment = None if raw_comment in ("", "-") else raw_comment

    try:
        transaction_id = add_transaction("income", amount, category, comment)
    except ValueError as error:
        await message.answer(f"Не удалось добавить доход.\n\nОшибка: {error}")
        return

    await message.answer(
        f"Доход добавлен #{transaction_id}\n"
        f"Сумма: {format_money(amount)}\n"
        f"Категория: {category}\n"
        f"Комментарий: {comment or '-'}"
    )