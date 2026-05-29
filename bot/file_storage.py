from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from aiogram import Bot
from aiogram.types import Document

from bot.database import DATA_DIR

UPLOADS_DIR = DATA_DIR / "uploads"


def sanitize_filename(filename: str) -> str:
    clean_name = re.sub(r"[^A-Za-zА-Яа-я0-9._ -]", "_", filename).strip()
    return clean_name or "uploaded_file.pdf"


async def save_pdf_document(bot: Bot, document: Document) -> dict[str, str | int]:
    if document.mime_type != "application/pdf" and not (document.file_name or "").lower().endswith(".pdf"):
        raise ValueError("Only PDF files are supported")

    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

    original_name = sanitize_filename(document.file_name or "uploaded_file.pdf")
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    saved_name = f"{timestamp}_{original_name}"
    destination = UPLOADS_DIR / saved_name

    telegram_file = await bot.get_file(document.file_id)
    await bot.download_file(telegram_file.file_path, destination)

    return {
        "original_name": original_name,
        "saved_name": saved_name,
        "path": str(destination),
        "size_bytes": destination.stat().st_size,
    }


def list_uploaded_files(limit: int = 10) -> list[dict[str, str | int]]:
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(
        [path for path in UPLOADS_DIR.iterdir() if path.is_file()],
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )

    result = []
    for path in files[:limit]:
        stat = path.stat()
        result.append(
            {
                "name": path.name,
                "path": str(path),
                "size_bytes": stat.st_size,
                "modified_at": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            }
        )

    return result
