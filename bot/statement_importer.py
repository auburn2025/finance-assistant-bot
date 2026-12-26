from __future__ import annotations

from hashlib import file_digest
import json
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


def statement_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def import_latest_pdf_expenses() -> dict[str, object]:
    pdf_path = get_latest_pdf()
    if pdf_path is None:
        raise FileNotFoundError("No uploaded PDF files found")

    digest = statement_digest(pdf_path)
    text = extract_text_from_pdf(pdf_path)
    if statement_digest(pdf_path) != digest:
        raise ValueError("Файл выписки изменился во время чтения")
    statement_type = detect_statement_type(text)
    operations = parse_statement_text(text)
    expense_operations = [operation for operation in operations if operation.is_expense]

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        migrate_receipts(connection)
        # Legacy imports have no verified file digest; do not infer one from a filename.
        if "file_sha256" not in {r[1] for r in connection.execute("PRAGMA table_info(statement_imports)")}:
            connection.execute("ALTER TABLE statement_imports ADD COLUMN file_sha256 TEXT")
        connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS statement_import_sha_idx ON statement_imports(file_sha256)")
        existing = connection.execute(
            "SELECT id FROM statement_imports WHERE file_sha256 = ?",
            (digest,),
        ).fetchone()
        if existing is None:
            same_name = connection.execute("SELECT id,file_sha256 FROM statement_imports WHERE file_name = ?", (pdf_path.name,)).fetchone()
            if same_name and same_name["file_sha256"] not in (None,digest):
                raise ValueError("Файл с таким именем уже импортирован, но его содержимое отличается")
            existing = same_name
        if existing:
            return {
                "file_name": pdf_path.name,
                "statement_type": statement_type,
                "already_imported": True,
                "imported_count": 0,
                "total_amount": 0.0,
            }

        total_amount = 0.0
        imported_count = matched_count = regular_count = review_count = 0

        cursor = connection.execute(
            """
            INSERT INTO statement_imports (
                file_name,
                statement_type,
                imported_count,
                total_amount,
                file_sha256
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (pdf_path.name, statement_type, 0, 0, digest),
        )
        import_id = int(cursor.lastrowid)

        for ordinal, operation in enumerate(expense_operations, 1):
            reconciliation = reconcile_bank(connection, import_id, ordinal, operation)
            if reconciliation == "matched":
                matched_count += 1
                continue
            if reconciliation == "matched_regular":
                regular_count += 1
                continue
            if reconciliation == "review":
                review_count += 1
                continue
            # Reissued or renamed historical statements may lack a verified file digest.
            # Do not silently drop potentially distinct purchases of the same price.
            overlap=connection.execute("""SELECT t.id FROM transactions t
                JOIN statement_imports si ON si.id=t.import_id
                JOIN categories cat ON cat.id=t.category_id
                WHERE si.id!=? AND si.statement_type=? AND t.type='expense'
                  AND t.operation_date=? AND round(t.amount*100)=?
                  AND (t.comment=? OR cat.name=?)""",
                (import_id,statement_type,operation.operation_date,round(operation.amount*100),
                 f"{statement_type} | {operation.description}",operation.category)).fetchall()
            if overlap:
                connection.execute("INSERT INTO receipt_bank_reconciliations VALUES(?,?,?,?,?)",
                    (import_id,ordinal,"review","[]",json.dumps({"kind":"overlapping_statement",
                     "date":operation.operation_date,"amount_kopecks":round(operation.amount*100),
                     "category":operation.category,"candidates":[r["id"] for r in overlap]},ensure_ascii=False)))
                review_count+=1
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
        "matched_regular_payments": regular_count,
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
        # A regular payment confirmed independently of the bank file survives its rollback.
        connection.execute("""UPDATE transactions SET import_id=NULL,
            comment='Регулярный платёж: '||(SELECT p.title FROM regular_payment_expenses e
                JOIN regular_payments p ON p.id=e.payment_id WHERE e.transaction_id=transactions.id)
                ||' | период '||(SELECT e.period FROM regular_payment_expenses e WHERE e.transaction_id=transactions.id)
                ||' | подтверждено пользователем'
            WHERE import_id=? AND EXISTS(SELECT 1 FROM regular_payment_expenses e WHERE e.transaction_id=transactions.id)""",
            (import_id,))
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