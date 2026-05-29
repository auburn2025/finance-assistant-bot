from __future__ import annotations

import sqlite3
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
DB_PATH = DATA_DIR / "finance_assistant.db"

DEFAULT_CATEGORIES = [
    "Продукты",
    "Ozon",
    "Бытовая химия",
    "Коммунальные услуги: свет, вода, мусор",
    "Газ отдельно",
    "Интернет",
    "Мобильная связь",
    "Кредит",
    "Аптеки / медицина",
    "Животные",
    "Автомобиль / бензин",
    "Штрафы",
    "Дом / стройматериалы",
    "Отец / уход",
    "Цифровые сервисы",
    "Прочее",
]


def get_connection() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def init_db() -> None:
    with get_connection() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS app_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.execute(
            """
            INSERT INTO app_meta (key, value)
            VALUES ('schema_version', '2')
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = CURRENT_TIMESTAMP
            """
        )
        connection.executemany(
            """
            INSERT OR IGNORE INTO categories (name)
            VALUES (?)
            """,
            [(name,) for name in DEFAULT_CATEGORIES],
        )
        connection.commit()


def get_db_status() -> dict[str, str]:
    init_db()
    with get_connection() as connection:
        row = connection.execute(
            "SELECT value FROM app_meta WHERE key = 'schema_version'"
        ).fetchone()
        category_count = connection.execute(
            "SELECT COUNT(*) AS count FROM categories WHERE is_active = 1"
        ).fetchone()

    return {
        "path": str(DB_PATH),
        "schema_version": row["value"] if row else "unknown",
        "category_count": str(category_count["count"] if category_count else 0),
    }


def list_categories() -> list[str]:
    init_db()
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT name
            FROM categories
            WHERE is_active = 1
            ORDER BY id
            """
        ).fetchall()

    return [row["name"] for row in rows]


def add_category(name: str) -> bool:
    normalized_name = " ".join(name.strip().split())
    if not normalized_name:
        raise ValueError("Category name is empty")

    init_db()
    with get_connection() as connection:
        try:
            connection.execute(
                "INSERT INTO categories (name) VALUES (?)",
                (normalized_name,),
            )
            connection.commit()
            return True
        except sqlite3.IntegrityError:
            return False
