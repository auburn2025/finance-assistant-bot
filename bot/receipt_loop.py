"""Import and notify using existing Telegram bot, no mail credentials."""
import asyncio
import logging
from pathlib import Path

from bot.receipt_importer import import_spool, pending_notifications, notified
from bot import utility_importer

async def receipt_import_loop(bot, chat_id, spool):
    while True:
        try:
            if not Path(spool).is_dir():
                raise RuntimeError("receipt spool not mounted")
            await asyncio.to_thread(import_spool,spool)
            if chat_id:
                events=await asyncio.to_thread(pending_notifications)
                for offset in range(0,len(events),10):
                    batch=events[offset:offset+10]
                    lines=[]
                    for event in batch:
                        prefix={"imported":"✅ Новый чек","matched":"🔗 Чек сопоставлен","review":"⚠️ На проверку"}.get(event["status"],"Чек")
                        lines.append(f"{prefix}: {event['note']}")
                    await bot.send_message(chat_id,"\n".join(lines))
                    await asyncio.to_thread(notified,[event["event_key"] for event in batch])
        except Exception as exc:
            # Do not log message contents, filesystem records or credentials.
            logging.error("Receipt import delayed: %s",type(exc).__name__)
        try:
            utility_spool=Path(spool)/"utilities"
            if utility_spool.is_dir():
                await asyncio.to_thread(utility_importer.import_spool,utility_spool)
                if chat_id:
                    events=await asyncio.to_thread(utility_importer.pending_notifications)
                    if events:
                        if len(events)>5:
                            from collections import Counter
                            counts=Counter(e["status"] for e in events)
                            lines=[f"🏠 ЖКУ: документов обработано {counts['recorded']}, требуют проверки {counts['review']}, только ссылки {counts['link_only']}."]
                        else:
                            lines=[("✅ " if e["status"]=="recorded" else "⚠️ ")+e["note"] for e in events]
                        await bot.send_message(chat_id,"\n".join(lines))
                        await asyncio.to_thread(utility_importer.notified,[e["event_key"] for e in events])
        except Exception as exc:
            logging.error("Utility import delayed: %s",type(exc).__name__)
        await asyncio.sleep(60)
