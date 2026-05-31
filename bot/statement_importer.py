from __future__ import annotations

from pathlib import Path

from bot.bank_statement_parser import detect_statement_type, parse_statement_text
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
    statement_type = detect_statement_type(text)
    operations = parse_statement_text(text)
    expense_operations = [operation for operation in operations if operation.is_expense]

    imported_count = 0
    total_amount = 0.0

    for operation in expense_operations:
        add_transaction(
            "expense",
            operation.amount,
            operation.category,
            f"{operation.operation_date} | {statement_type} | {operation.description}",
        )
        imported_count += 1
        total_amount += operation.amount

    marker_path.write_text(
        f"file={pdf_path.name}\n"
        f"statement_type={statement_type}\n"
        f"imported_count={imported_count}\n"
        f"total_amount={total_amount:.2f}\n",
        encoding="utf-8",
)

    return {
        "file_name": pdf_path.name,
        "statement_type": statement_type,
        "already_imported": False,
        "imported_count": imported_count,
        "total_amount": total_amount,
}

def list_import_markers() -> list[dict[str, str]]:
    IMPORTS_DIR.mkdir(parents=True, exist_ok=True)

    markers = sorted(
        [path for path in IMPORTS_DIR.glob("*.imported") if path.is_file()],
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )

    result = []
    for path in markers:
        data = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                data[key.strip()] = value.strip()

        result.append(
            {
                "marker_name": path.name,
                "file": data.get("file", path.name.removesuffix(".imported")),
                "statement_type": data.get("statement_type", "unknown"),
                "imported_count": data.get("imported_count", "0"),
                "total_amount": data.get("total_amount", "0"),
            }
        )

    return result


def rollback_latest_pdf_import() -> dict[str, object]:
    markers = list_import_markers()
    if not markers:
        return {
            "rolled_back": False,
            "reason": "No imports found",
            "deleted_count": 0,
            "file_name": "",
        }

    latest = markers[0]
    marker_path = IMPORTS_DIR / latest["marker_name"]
    imported_count = int(latest["imported_count"])

    if imported_count <= 0:
        marker_path.unlink(missing_ok=True)
        return {
            "rolled_back": True,
            "reason": "Empty import marker removed",
            "deleted_count": 0,
            "file_name": latest["file"],
        }

    from bot.database import get_connection

    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT id
            FROM transactions
            ORDER BY id DESC
            LIMIT ?
            """,
            (imported_count,),
        ).fetchall()

        transaction_ids = [row["id"] for row in rows]

        if transaction_ids:
            placeholders = ",".join("?" for _ in transaction_ids)
            connection.execute(
                f"DELETE FROM transactions WHERE id IN ({placeholders})",
                transaction_ids,
            )
            connection.commit()

    marker_path.unlink(missing_ok=True)

    return {
        "rolled_back": True,
        "reason": "",
        "deleted_count": len(transaction_ids),
        "file_name": latest["file"],
    }