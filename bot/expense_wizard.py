from __future__ import annotations

from datetime import datetime

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.database import add_transaction, check_budget_limits, list_categories

router = Router()

CATEGORY_GROUPS: dict[str, list[str]] = {
    "🛒 Покупки": ["Продукты", "Маркетплейсы", "Бытовая химия", "Ozon", "Алкоголь"],
    "🚗 Авто": ["Автомобиль / бензин", "Автомобиль / страховка", "Штрафы"],
    "🏠 Дом": ["Коммунальные услуги: свет, вода, мусор", "Газ отдельно", "Дом / стройматериалы", "Интернет"],
    "💊 Здоровье": ["Аптеки / медицина", "Отец / уход"],
    "📱 Связь и сервисы": ["Мобильная связь", "Цифровые сервисы"],
    "🔁 Обязательные": ["Кредит", "Животные"],
    "📦 Прочее": ["Прочее"],
}


class ExpenseWizard(StatesGroup):
    waiting_for_amount = State()
    waiting_for_group = State()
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


def get_group_categories(group_name: str) -> list[str]:
    active_categories = set(list_categories())
    configured = CATEGORY_GROUPS.get(group_name, [])
    return [category for category in configured if category in active_categories]


def build_group_keyboard() -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []

    for index, group_name in enumerate(CATEGORY_GROUPS.keys()):
        if get_group_categories(group_name):
            rows.append(
                [
                    InlineKeyboardButton(
                        text=group_name,
                        callback_data=f"expense_group:{index}",
                    )
                ]
            )

    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="expense_cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_category_keyboard(group_name: str) -> InlineKeyboardMarkup:
    categories = get_group_categories(group_name)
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

    rows.append([InlineKeyboardButton(text="⬅️ Группы", callback_data="expense_back_to_groups")])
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
    await state.set_state(ExpenseWizard.waiting_for_group)
    await message.answer(
        f"Сумма: {format_money(amount)}\n\n"
        "Выбери группу:",
        reply_markup=build_group_keyboard(),
    )


@router.callback_query(ExpenseWizard.waiting_for_group, F.data.startswith("expense_group:"))
async def expense_wizard_group(callback: CallbackQuery, state: FSMContext) -> None:
    raw_index = callback.data.split(":", 1)[1]
    group_names = list(CATEGORY_GROUPS.keys())

    try:
        group_index = int(raw_index)
        group_name = group_names[group_index]
    except (ValueError, IndexError):
        await callback.answer("Группа не найдена", show_alert=True)
        return

    categories = get_group_categories(group_name)
    if not categories:
        await callback.answer("В группе нет активных категорий", show_alert=True)
        return

    await state.update_data(group_name=group_name)
    await state.set_state(ExpenseWizard.waiting_for_category)
    await callback.message.edit_text(
        f"Группа: {group_name}\n\n"
        "Выбери категорию:",
        reply_markup=build_category_keyboard(group_name),
    )
    await callback.answer()


@router.callback_query(ExpenseWizard.waiting_for_category, F.data == "expense_back_to_groups")
async def expense_wizard_back_to_groups(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(ExpenseWizard.waiting_for_group)
    await callback.message.edit_text(
        "Выбери группу:",
        reply_markup=build_group_keyboard(),
    )
    await callback.answer()


@router.callback_query(ExpenseWizard.waiting_for_category, F.data.startswith("expense_category:"))
async def expense_wizard_category(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    group_name = str(data.get("group_name", ""))
    raw_index = callback.data.split(":", 1)[1]

    try:
        category_index = int(raw_index)
        categories = get_group_categories(group_name)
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


@router.callback_query(F.data == "expense_cancel")
async def expense_wizard_cancel(callback: CallbackQuery, state: FSMContext) -> None:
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
        
@router.callback_query(F.data == "op:expense_wizard")
async def cb_expense_wizard(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(ExpenseWizard.waiting_for_amount)

    await callback.message.edit_text(
        "Добавление расхода.\n\n"
        "Введи сумму.\n"
        "Пример: 750"
    )
    await callback.answer()