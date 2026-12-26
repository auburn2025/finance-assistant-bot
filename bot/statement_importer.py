from __future__ import annotations

from pathlib import Path

from bot.bank_statement_parser import detect_statement_type, parse_statement_text
from bot.database import get_connection
from bot.receipt_importer import migrate_receipts, reconcile_bank, rollback_bank_receipts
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

    text = extract_text_from_pdf(pdf_path)
    statement_type = detect_statement_type(text)
    operations = parse_statement_text(text)
    expense_operations = [operation for operation in operations if operation.is_expense]

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        migrate_receipts(connection)
        existing = connection.execute(
            "SELECT id FROM statement_imports WHERE file_name = ?",
            (pdf_path.name,),
        ).fetchone()

        if existing:
            return {
                "file_name": pdf_path.name,
                "statement_type": statement_type,
                "already_imported": True,
                "imported_count": 0,
                "total_amount": 0.0,
            }

        total_amount = 0.0
        imported_count = matched_count = review_count = 0

        cursor = connection.execute(
            """
            INSERT INTO statement_imports (
                file_name,
                statement_type,
                imported_count,
                total_amount
            )
            VALUES (?, ?, ?, ?)
            """,
            (pdf_path.name, statement_type, 0, 0),
        )
        import_id = int(cursor.lastrowid)

        for ordinal, operation in enumerate(expense_operations, 1):
            reconciliation = reconcile_bank(connection, import_id, ordinal, operation)
            if reconciliation == "matched":
                matched_count += 1
                continue
            if reconciliation == "review":
                review_count += 1
                continue
            category_row = connection.execute(
                """
                SELECT id
                FROM categories
                WHERE lower(name) = lower(?) AND is_active = 1
                """,
                (operation.category,),
            ).fetchone()

            if category_row is None:
                raise ValueError(f"Unknown category: {operation.category}")

            connection.execute(
                """
                INSERT INTO transactions (
                    type,
                    amount,
                    category_id,
                    comment,
                    import_id,
                    operation_date
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    "expense",
                    operation.amount,
                    int(category_row["id"]),
                    f"{statement_type} | {operation.description}",
                    import_id,
                    operation.operation_date,
                ),
            )

            imported_count += 1
            total_amount += operation.amount

        connection.execute("UPDATE statement_imports SET imported_count=?,total_amount=? WHERE id=?",
                           (imported_count, total_amount, import_id))
        connection.commit()

    return {
        "file_name": pdf_path.name,
        "statement_type": statement_type,
        "already_imported": False,
        "imported_count": imported_count,
        "matched_receipts": matched_count,
        "receipt_review_count": review_count,
        "total_amount": total_amount,
    }


def list_import_markers() -> list[dict[str, str]]:
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT
                id,
                file_name,
                statement_type,
                imported_count,
                total_amount,
                imported_at
            FROM statement_imports
            ORDER BY id DESC
            LIMIT 20
            """
        ).fetchall()

    return [
        {
            "id": str(row["id"]),
            "file": row["file_name"],
            "statement_type": row["statement_type"],
            "imported_count": str(row["imported_count"]),
            "total_amount": str(row["total_amount"]),
            "imported_at": row["imported_at"],
        }
        for row in rows
    ]


def rollback_latest_pdf_import() -> dict[str, object]:
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        migrate_receipts(connection)
        latest = connection.execute(
            """
            SELECT
                id,
                file_name,
                statement_type,
                imported_count
            FROM statement_imports
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()

        if latest is None:
            return {
                "rolled_back": False,
                "reason": "No imports found",
                "deleted_count": 0,
                "file_name": "",
                "statement_type": "unknown",
            }

        import_id = int(latest["id"])

        rollback_bank_receipts(connection, import_id)
        cursor = connection.execute(
            "DELETE FROM transactions WHERE import_id = ?",
            (import_id,),
        )
        deleted_count = cursor.rowcount

        connection.execute(
            "DELETE FROM statement_imports WHERE id = ?",
            (import_id,),
        )

        connection.commit()

    return {
        "rolled_back": True,
        "reason": "",
        "deleted_count": deleted_count,
        "file_name": latest["file_name"],
        "statement_type": latest["statement_type"],
    }