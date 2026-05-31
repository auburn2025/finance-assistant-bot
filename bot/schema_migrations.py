from __future__ import annotations

from bot.database import get_connection, init_db

SCHEMA_VERSION = "8"


def migrate_to_schema_8() -> None:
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
            CREATE TABLE IF NOT EXISTS budget_limits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category_id INTEGER NOT NULL,
                monthly_limit REAL NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(category_id),
                FOREIGN KEY(category_id) REFERENCES categories(id)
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
migrate_to_schema_7 = migrate_to_schema_8