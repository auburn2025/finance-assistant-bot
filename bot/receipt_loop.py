"""Import and notify using existing Telegram bot, no mail credentials."""
import asyncio
import logging
from pathlib import Path

from bot.receipt_importer import import_spool, pending_notifications, notified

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
        await asyncio.sleep(60)
