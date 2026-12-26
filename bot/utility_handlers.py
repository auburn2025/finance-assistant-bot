"""Restricted Telegram retrieval of original utility PDFs."""
from __future__ import annotations

import asyncio
import re
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from bot.config import load_settings
from bot.utility_importer import get_document, list_documents

router=Router()


def owner_chat(message, user_id, owner_id, allow_group=False):
    if not isinstance(message,Message) or owner_id is None or message.chat.id!=owner_id or user_id is None:
        return False
    if message.chat.type=="private":
        return user_id==owner_id
    return allow_group and message.chat.type in {"group","supergroup"}


def authorized_chat(message, user_id):
    settings=load_settings()
    return owner_chat(message,user_id,settings.notify_chat_id,settings.utility_docs_allow_group)


async def send_pdf(message,raw):
    if not re.fullmatch(r"[1-9]\d{0,17}",raw):
        await message.answer("Укажи номер документа: /utility_pdf 1");return
    try:record=await asyncio.to_thread(get_document,int(raw))
    except ValueError:
        await message.answer("Не удалось проверить целостность PDF.");return
    if record is None:
        await message.answer("Документ не найден.");return
    await message.answer_document(BufferedInputFile(record["pdf"],filename=record["filename"]),
                                  caption="Оригинал квитанции из финансовой базы.")


@router.message(Command("utility_docs"))
async def cmd_utility_docs(message:Message):
    if not authorized_chat(message,message.from_user.id if message.from_user else None):return
    parts=(message.text or "").split(maxsplit=1)
    try:docs=await asyncio.to_thread(list_documents,parts[1].strip() if len(parts)==2 else None)
    except ValueError:
        await message.answer("Укажи месяц: /utility_docs 2026-11");return
    if not docs:
        await message.answer("За этот период оригиналов PDF пока нет.");return
    buttons=[]
    for d in docs:
        label=f"PDF №{d['id']} • {d['period'] or 'На проверку'} • {d['utilities'] or d['sources'] or 'ЖКУ'}"
        buttons.append([InlineKeyboardButton(text=label[:90],callback_data=f"utility_pdf:{d['id']}")])
    await message.answer("Последние оригиналы квитанций. Выбери PDF; для другого месяца /utility_docs YYYY-MM.",
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))


@router.message(Command("utility_pdf"))
async def cmd_utility_pdf(message:Message):
    if not authorized_chat(message,message.from_user.id if message.from_user else None):return
    parts=(message.text or "").split(maxsplit=1)
    await send_pdf(message,parts[1].strip() if len(parts)==2 else "")


@router.callback_query(F.data.startswith("utility_pdf:"))
async def cb_utility_pdf(callback:CallbackQuery):
    if not authorized_chat(callback.message,callback.from_user.id):
        await callback.answer("Недоступно",show_alert=True);return
    await callback.answer()
    await send_pdf(callback.message,(callback.data or "").split(":",1)[-1])
