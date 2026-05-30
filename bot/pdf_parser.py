from __future__ import annotations

from pathlib import Path

import fitz

from bot.file_storage import UPLOADS_DIR


def get_latest_pdf() -> Path | None:
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    pdf_files = sorted(
        [path for path in UPLOADS_DIR.glob('*.pdf') if path.is_file()],
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    return pdf_files[0] if pdf_files else None


def extract_text_from_pdf(pdf_path: Path) -> str:
    text_parts: list[str] = []

    with fitz.open(pdf_path) as document:
        for page in document:
            text_parts.append(page.get_text())

    return '\n'.join(text_parts).strip()


def get_latest_pdf_text(max_length: int = 4000) -> dict[str, str]:
    pdf_path = get_latest_pdf()
    if pdf_path is None:
        raise FileNotFoundError('No uploaded PDF files found')

    text = extract_text_from_pdf(pdf_path)

    return {
        'file_name': pdf_path.name,
        'text': text[:max_length],
        'full_length': str(len(text)),
    }
