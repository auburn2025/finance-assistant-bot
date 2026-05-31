from dataclasses import dataclass
import os


@dataclass(frozen=True)
class Settings:
    bot_token: str
    notify_chat_id: int | None = None


def load_settings() -> Settings:
    bot_token = os.getenv("BOT_TOKEN")
    if not bot_token:
        raise RuntimeError("BOT_TOKEN is not set")

    raw_notify_chat_id = os.getenv("NOTIFY_CHAT_ID")
    notify_chat_id = int(raw_notify_chat_id) if raw_notify_chat_id else None

    return Settings(
        bot_token=bot_token,
        notify_chat_id=notify_chat_id,
    )