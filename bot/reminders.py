from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.database import list_upcoming_regular_payments


def format_money(value: float | None) -> str:
    if value is None:
        return "без суммы"
    return f"{value:,.2f}".replace(",", " ").replace(".", ",") + " ₽"


def build_upcoming_reminder_text(days_ahead: int = 7) -> str | None:
    payments = list_upcoming_regular_payments(days_ahead)

    if not payments:
        return None

    lines = []

    for item in payments:
        amount = format_money(float(item["amount"])) if item["amount"] is not None else "без суммы"
        category = item["category"] or "без категории"

        days_left = int(item["days_left"])
        if days_left == 0:
            left_text = "сегодня"
        elif days_left == 1:
            left_text = "завтра"
        else:
            left_text = f"через {days_left} дн."

        lines.append(
            f"#{item['id']} {item['title']}\n"
            f"Дата: {item['due_date']} ({left_text})\n"
            f"Сумма: {amount}\n"
            f"Категория: {category}"
        )

    return "🔔 Ближайшие регулярные платежи:\n\n" + "\n\n".join(lines)


async def regular_payment_reminder_loop(
    bot: Bot,
    notify_chat_id: int | None,
    reminder_times: list[tuple[int, int, int]] | None = None,
) -> None:
    if notify_chat_id is None:
        logging.info("Regular reminder disabled: NOTIFY_CHAT_ID is not set")
        return

    if reminder_times is None:
        reminder_times = [
            (8, 30, 7),
            (12, 30, 1),
            (18, 15, 0),
        ]

    while True:
        now = datetime.now()

        candidates = []
        for hour, minute, days_ahead in reminder_times:
            run_at = now.replace(
                hour=hour,
                minute=minute,
                second=0,
                microsecond=0,
            )

            if run_at <= now:
                run_at += timedelta(days=1)

            candidates.append(
                {
                    "run_at": run_at,
                    "days_ahead": days_ahead,
                }
            )

        next_item = min(candidates, key=lambda item: item["run_at"])
        next_run = next_item["run_at"]
        days_ahead = int(next_item["days_ahead"])
        sleep_seconds = (next_run - now).total_seconds()

        logging.info(
            "Next regular reminder run at %s; days_ahead=%s",
            next_run,
            days_ahead,
        )

        await asyncio.sleep(sleep_seconds)

        try:
            text = build_upcoming_reminder_text(days_ahead)
            if text:
                keyboard = build_upcoming_reminder_keyboard(days_ahead)
                await bot.send_message(
                    notify_chat_id,
                    text,
                    reply_markup=keyboard,
                )
                logging.info(
                    "Regular payment reminder sent; days_ahead=%s",
                    days_ahead,
                )
            else:
                logging.info(
                    "Regular payment reminder skipped: no upcoming payments; days_ahead=%s",
                    days_ahead,
                )
        except Exception:
            logging.exception("Failed to send regular payment reminder")

def build_upcoming_reminder_keyboard(days_ahead: int = 7) -> InlineKeyboardMarkup | None:
    payments = list_upcoming_regular_payments(days_ahead)

    if not payments:
        return None

    rows = []

    for item in payments:
        payment_id = int(item["id"])
        period = datetime.strptime(item["due_date"],"%d.%m.%Y").strftime("%Y-%m")
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"✅ Оплачено #{payment_id}",
                    callback_data=f"regular_paid:{payment_id}:{period}",
                ),
                InlineKeyboardButton(
                    text=f"↩️ Снять #{payment_id}",
                    callback_data=f"regular_unpaid:{payment_id}:{period}",
                ),
            ]
        )

    return InlineKeyboardMarkup(inline_keyboard=rows)