from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

from aiogram import Bot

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
    hour: int = 9,
    minute: int = 0,
    days_ahead: int = 7,
) -> None:
    if notify_chat_id is None:
        logging.info("Regular reminder disabled: NOTIFY_CHAT_ID is not set")
        return

    while True:
        now = datetime.now()
        next_run = now.replace(hour=hour, minute=minute, second=0, microsecond=0)

        if next_run <= now:
            next_run += timedelta(days=1)

        sleep_seconds = (next_run - now).total_seconds()
        logging.info("Next regular reminder run at %s", next_run)

        await asyncio.sleep(sleep_seconds)

        try:
            text = build_upcoming_reminder_text(days_ahead)
            if text:
                await bot.send_message(notify_chat_id, text)
        except Exception:
            logging.exception("Failed to send regular payment reminder")