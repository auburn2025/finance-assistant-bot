from __future__ import annotations

from bot.database import get_connection, init_db

SCHEMA_VERSION = "7"


def migrate_to_schema_7() -> None:
    init_db()

    with get_connection() as connection:
        columns = connection.execute("PRAGMA table_info(transactions)").fetchall()
        column_names = {row["name"] for row in columns}

        if "import_id" not in column_names:
            connection.execute("ALTER TABLE transactions ADD COLUMN import_id INTEGER")

        if "operation_date" not in column_names:
            connection.execute("ALTER TABLE transactions ADD COLUMN operation_date TEXT")

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS statement_imports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                file_name TEXT NOT NULL UNIQUE,
                statement_type TEXT NOT NULL DEFAULT 'unknown',
                imported_count INTEGER NOT NULL DEFAULT 0,
                total_amount REAL NOT NULL DEFAULT 0,
                imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        connection.execute(
            """
            INSERT INTO app_meta (key, value)
            VALUES ('schema_version', ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = CURRENT_TIMESTAMP
            """,
            (SCHEMA_VERSION,),
        )

        connection.commit()


# совместимость со старым импортом
migrate_to_schema_6 = migrate_to_schema_7