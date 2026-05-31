from __future__ import annotations

from datetime import datetime

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.database import get_budget_report, list_categories, set_budget_limit

router = Router()


class BudgetLimitWizard(StatesGroup):
    waiting_for_category = State()
    waiting_for_limit = State()


def format_money(value: float | None) -> str:
    if value is None:
        return "без суммы"
    return f"{value:,.2f}".replace(",", " ").replace(".", ",") + " ₽"


def parse_amount(raw_value: str) -> float:
    normalized = raw_value.replace(",", ".").replace("_", "").strip()
    amount = float(normalized)
    if amount < 0:
        raise ValueError("Amount must not be negative")
    return amount

def settings_back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Настройки", callback_data="menu:settings")]
        ]
    )

def build_category_keyboard() -> InlineKeyboardMarkup:
    categories = list_categories()
    rows: list[list[InlineKeyboardButton]] = []

    for index, category in enumerate(categories):
        rows.append(
            [
                InlineKeyboardButton(
                    text=category,
                    callback_data=f"budget_category:{index}",
                )
            ]
        )

    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="budget_cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_short_budget_report_text() -> str:
    now = datetime.now()
    report = get_budget_report(now.year, now.month)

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
            delta_text = f"Остаток: {format_money(abs(delta))}"

        lines.append(
            f"{status} {item['category']}: "
            f"{format_money(actual)} / {format_money(limit)} "
            f"({percent}%)\n"
            f"{delta_text}"
        )

    total_delta = total_actual - total_limit
    if total_delta > 0:
        total_delta_text = f"Общий перерасход: {format_money(total_delta)}"
    else:
        total_delta_text = f"Общий остаток: {format_money(abs(total_delta))}"

    return (
        f"План / факт текущего месяца\n\n"
        f"План: {format_money(total_limit)}\n"
        f"Факт: {format_money(total_actual)}\n"
        f"{total_delta_text}\n\n"
        + "\n\n".join(lines[:12])
    )


@router.callback_query(F.data == "budget:set_limit")
async def cb_budget_set_limit(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(BudgetLimitWizard.waiting_for_category)

    await callback.message.edit_text(
        "Настройка лимита бюджета.\n\n"
        "Выбери категорию:",
        reply_markup=build_category_keyboard(),
    )
    await callback.answer()


@router.callback_query(BudgetLimitWizard.waiting_for_category, F.data.startswith("budget_category:"))
async def cb_budget_limit_category(callback: CallbackQuery, state: FSMContext) -> None:
    raw_index = callback.data.split(":", 1)[1]

    try:
        category_index = int(raw_index)
        categories = list_categories()
        category = categories[category_index]
    except (ValueError, IndexError):
        await callback.answer("Категория не найдена", show_alert=True)
        return

    await state.update_data(category=category)
    await state.set_state(BudgetLimitWizard.waiting_for_limit)

    await callback.message.edit_text(
        f"Категория: {category}\n\n"
        "Введи месячный лимит.\n"
        "Пример: 15000\n\n"
        "Чтобы поставить 0, введи 0."
    )
    await callback.answer()


@router.callback_query(F.data == "budget_cancel")
async def cb_budget_limit_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.message.edit_text(
        "Настройка лимита отменена.",
        reply_markup=settings_back_keyboard(),
    )
    await callback.answer()


@router.message(BudgetLimitWizard.waiting_for_limit)
async def budget_limit_amount(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    category = str(data["category"])

    try:
        limit = parse_amount(message.text or "")
    except ValueError:
        await message.answer(
            "Некорректный лимит.\n\n"
            "Введи число, например: 15000"
        )
        return

    await state.clear()

    if not set_budget_limit(category, limit):
        await message.answer(f"Категория не найдена: {category}")
        return

    await message.answer(
        f"Лимит установлен.\n\n"
        f"Категория: {category}\n"
        f"Лимит: {format_money(limit)}"
    )

    await message.answer(build_short_budget_report_text())