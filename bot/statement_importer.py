from __future__ import annotations

from pathlib import Path

from bot.bank_statement_parser import parse_statement_text
from bot.database import add_transaction
from bot.file_storage import UPLOADS_DIR
from bot.pdf_parser import extract_text_from_pdf, get_latest_pdf

IMPORTS_DIR = UPLOADS_DIR.parent / "imports"


def get_import_marker_path(pdf_path: Path) -> Path:
    safe_name = pdf_path.name.replace("/", "_").replace("\\", "_")
    return IMPORTS_DIR / f"{safe_name}.imported"


def import_latest_pdf_expenses() -> dict[str, object]:
    pdf_path = get_latest_pdf()
    if pdf_path is None:
        raise FileNotFoundError("No uploaded PDF files found")

    IMPORTS_DIR.mkdir(parents=True, exist_ok=True)

    marker_path = get_import_marker_path(pdf_path)
    if marker_path.exists():
        return {
            "file_name": pdf_path.name,
            "already_imported": True,
            "imported_count": 0,
            "total_amount": 0.0,
        }

    text = extract_text_from_pdf(pdf_path)
    operations = parse_statement_text(text)
    expense_operations = [operation for operation in operations if operation.is_expense]

    imported_count = 0
    total_amount = 0.0

    for operation in expense_operations:
        add_transaction(
            "expense",
            operation.amount,
            operation.category,
            f"{operation.operation_date} | {operation.description}",
        )
        imported_count += 1
        total_amount += operation.amount

    marker_path.write_text(
        f"file={pdf_path.name}\n"
        f"imported_count={imported_count}\n"
        f"total_amount={total_amount:.2f}\n",
        encoding="utf-8",
    )

    return {
        "file_name": pdf_path.name,
        "already_imported": False,
        "imported_count": imported_count,
        "total_amount": total_amount,
    }