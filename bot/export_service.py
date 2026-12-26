from __future__ import annotations

import csv
import tempfile
from datetime import datetime
from pathlib import Path

from bot.database import get_connection


EXPORT_COLUMNS = [
    "id",
    "type",
    "operation_date",
    "amount",
    "category",
    "comment",
    "source",
    "statement_type",
    "statement_file",
    "created_at",
]


def export_transactions_csv(
    year: int | None = None,
    month: int | None = None,
) -> dict[str, str]:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    where_sql = ""
    params: tuple[str, ...] = ()

    if year is not None and month is not None:
        period = f"%.{month:02d}.{year}"
        where_sql = "WHERE t.operation_date LIKE ?"
        params = (period,)
        file_name = f"transactions_{year}_{month:02d}_{timestamp}.csv"
    else:
        file_name = f"transactions_all_{timestamp}.csv"

    query = f"""
        SELECT
            t.id,
            t.type,
            t.operation_date,
            t.amount,
            c.name AS category,
            t.comment,
            CASE
                WHEN si.statement_type IS NOT NULL THEN si.statement_type
                WHEN EXISTS(SELECT 1 FROM receipt_records rr WHERE rr.transaction_id=t.id) THEN 'receipt'
                ELSE 'manual'
            END AS source,
            COALESCE(si.statement_type, '') AS statement_type,
            COALESCE(si.file_name, '') AS statement_file,
            t.created_at
        FROM transactions t
        JOIN categories c
            ON c.id = t.category_id
        LEFT JOIN statement_imports si
            ON si.id = t.import_id
        {where_sql}
        ORDER BY
            CASE
                WHEN t.operation_date IS NULL THEN 1
                ELSE 0
            END,
            t.operation_date,
            t.id
    """

    temp_dir = Path(tempfile.gettempdir())
    file_path = temp_dir / file_name

    with get_connection() as connection:
        rows = connection.execute(query, params).fetchall()

    with file_path.open("w", newline="", encoding="utf-8-sig") as csv_file:
        writer = csv.DictWriter(
            csv_file,
            fieldnames=EXPORT_COLUMNS,
            delimiter=";",
        )
        writer.writeheader()

        for row in rows:
            item = dict(row)
            writer.writerow(
                {
                    "id": item.get("id"),
                    "type": item.get("type"),
                    "operation_date": item.get("operation_date") or "",
                    "amount": item.get("amount"),
                    "category": item.get("category") or "",
                    "comment": item.get("comment") or "",
                    "source": item.get("source") or "",
                    "statement_type": item.get("statement_type") or "",
                    "statement_file": item.get("statement_file") or "",
                    "created_at": item.get("created_at") or "",
                }
            )

    return {
        "path": str(file_path),
        "file_name": file_name,
        "rows_count": str(len(rows)),
    }