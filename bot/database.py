from __future__ import annotations

import csv
import sqlite3
import shutil

from pathlib import Path
from typing import Literal
from datetime import date, datetime

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
DB_PATH = DATA_DIR / "finance_assistant.db"
CONFIG_DIR = PROJECT_ROOT / "config"
CLASSIFICATION_RULES_CSV_PATH = CONFIG_DIR / "classification_rules.csv"

TransactionType = Literal["expense", "income"]

DEFAULT_CATEGORIES = [
    "Продукты",
    "Ozon",
    "Бытовая химия",
    "Коммунальные услуги: свет, вода, мусор",
    "Газ отдельно",
    "Электроэнергия",
    "Вода и водоотведение",
    "Вывоз мусора",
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

CREDIT_PAYMENT_TITLE = "Платёж по кредиту Альфа-Банк"

DEFAULT_REGULAR_PAYMENTS = [
    ("Распределить зарплату", 10, None, "Прочее"),
    ("Загрузить выписки и разобрать бюджет", 11, None, "Прочее"),
    ("Снять / передать показания: газ, вода, свет", 23, None, "Коммунальные услуги: свет, вода, мусор"),
    ("Проверить деньги на кредит и сделать перевод в Альфа-Банк", 25, 11000.0, "Кредит"),
    ("Оплатить коммунальные услуги", 27, 3250.0, "Коммунальные услуги: свет, вода, мусор"),
    (CREDIT_PAYMENT_TITLE, 27, 11000.0, "Кредит"),
]

DEFAULT_CLASSIFICATION_RULES = [
    ("Ozon Банк", "Ozon"),
    ("Ozon", "Ozon"),
    ("Госуслуги", "Штрафы"),
    ("Ростелеком", "Интернет"),
    ("Билайн", "Мобильная связь"),
    ("Yota", "Мобильная связь"),
    ("Газпром АЗС", "Автомобиль / бензин"),
    ("Газпром межрегионгаз", "Газ отдельно"),
    ("Электроэнергия", "Электроэнергия"),
    ("Электроснабжение", "Электроэнергия"),
    ("Энергосбыт", "Электроэнергия"),
    ("Водоснабжение", "Вода и водоотведение"),
    ("Водоотведение", "Вода и водоотведение"),
    ("Водоканал", "Вода и водоотведение"),
    ("Обращение с ТКО", "Вывоз мусора"),
    ("Вывоз мусора", "Вывоз мусора"),
    ("Пушистый Друг", "Животные"),
    ("Астраханские аптеки", "Аптеки / медицина"),
    ("Аптека QR", "Аптеки / медицина"),
    ("Аптека", "Аптеки / медицина"),
    ("Пятёрочка", "Продукты"),
    ("Пятерочка", "Продукты"),
    ("Магнит", "Продукты"),
    ("Лента", "Продукты"),
    ("Пекарня Любимая", "Продукты"),
    ("Казимагомедов", "Дом / стройматериалы"),
    ("Казимагомедов М.А.", "Дом / стройматериалы"),
    ("ИП Петросян", "Дом / стройматериалы"),
    ("ИП Петросян О.К.", "Дом / стройматериалы"),
    ("OnliPay", "Цифровые сервисы"),
    ("OpenAI", "Цифровые сервисы"),
    ("ChatGPT Plus", "Цифровые сервисы"),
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
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                type TEXT NOT NULL CHECK(type IN ('expense', 'income')),
                amount REAL NOT NULL CHECK(amount > 0),
                category_id INTEGER NOT NULL,
                comment TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(category_id) REFERENCES categories(id)
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS regular_payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL UNIQUE,
                day_of_month INTEGER NOT NULL CHECK(day_of_month BETWEEN 1 AND 31),
                amount REAL,
                category_id INTEGER,
                is_active INTEGER NOT NULL DEFAULT 1,
                last_paid_at TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(category_id) REFERENCES categories(id)
            )
            """
        )
        connection.execute("""
            CREATE TABLE IF NOT EXISTS regular_payment_expenses (
                payment_id INTEGER NOT NULL,
                period TEXT NOT NULL,
                transaction_id INTEGER NOT NULL UNIQUE,
                confirmed INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY(payment_id, period)
            )
        """)
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS classification_rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                keyword TEXT NOT NULL UNIQUE,
                category_id INTEGER NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(category_id) REFERENCES categories(id)
            )
            """
        )
        connection.execute(
            """
            INSERT OR IGNORE INTO app_meta (key, value)
            VALUES ('schema_version', '7')
            """
        )
        connection.executemany(
            """
            INSERT OR IGNORE INTO categories (name)
            VALUES (?)
            """,
            [(name,) for name in DEFAULT_CATEGORIES],
        )
        for title, day, amount, category in DEFAULT_REGULAR_PAYMENTS:
            category_id = connection.execute(
                "SELECT id FROM categories WHERE name = ?",
                (category,),
            ).fetchone()["id"]
            connection.execute(
                """
                INSERT OR IGNORE INTO regular_payments (title, day_of_month, amount, category_id)
                VALUES (?, ?, ?, ?)
                """,
                (title, day, amount, category_id),
            )
        for keyword, category in DEFAULT_CLASSIFICATION_RULES:
            category_id = connection.execute(
                "SELECT id FROM categories WHERE name = ?",
                (category,),
            ).fetchone()["id"]
            connection.execute(
                """
                INSERT OR IGNORE INTO classification_rules (keyword, category_id)
                VALUES (?, ?)
                """,
                (keyword, category_id),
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
        transaction_count = connection.execute(
            "SELECT COUNT(*) AS count FROM transactions"
        ).fetchone()
        regular_count = connection.execute(
            "SELECT COUNT(*) AS count FROM regular_payments WHERE is_active = 1"
        ).fetchone()
        rules_count = connection.execute(
            "SELECT COUNT(*) AS count FROM classification_rules WHERE is_active = 1"
        ).fetchone()

    return {
        "path": str(DB_PATH),
        "schema_version": row["value"] if row else "unknown",
        "category_count": str(category_count["count"] if category_count else 0),
        "transaction_count": str(transaction_count["count"] if transaction_count else 0),
        "regular_count": str(regular_count["count"] if regular_count else 0),
        "rules_count": str(rules_count["count"] if rules_count else 0),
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


def find_category_id(category_name: str) -> int | None:
    normalized_name = " ".join(category_name.strip().split())
    if not normalized_name:
        return None

    init_db()
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT id
            FROM categories
            WHERE lower(name) = lower(?) AND is_active = 1
            """,
            (normalized_name,),
        ).fetchone()

    return int(row["id"]) if row else None


def add_transaction(
    transaction_type: str,
    amount: float,
    category_name: str,
    comment: str | None = None,
    operation_date: str | None = None,
) -> int:
    init_db()

    if transaction_type not in ("income", "expense"):
        raise ValueError("Transaction type must be income or expense")

    if amount <= 0:
        raise ValueError("Amount must be positive")

    if operation_date is None:
        operation_date = datetime.now().strftime("%d.%m.%Y")

    with get_connection() as connection:
        category = connection.execute(
            """
            SELECT id
            FROM categories
            WHERE lower(name) = lower(?)
              AND is_active = 1
            """,
            (category_name,),
        ).fetchone()

        if category is None:
            raise ValueError(f"Unknown category: {category_name}")

        cursor = connection.execute(
            """
            INSERT INTO transactions (
                type,
                amount,
                category_id,
                comment,
                operation_date
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                transaction_type,
                amount,
                int(category["id"]),
                comment,
                operation_date,
            ),
        )

        connection.commit()

        return int(cursor.lastrowid)


def list_recent_transactions(limit: int = 10) -> list[dict[str, str]]:
    init_db()
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT
                t.id,
                t.type,
                t.amount,
                c.name AS category,
                COALESCE(t.comment, '') AS comment,
                t.created_at
            FROM transactions t
            JOIN categories c ON c.id = t.category_id
            ORDER BY t.id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

    return [dict(row) for row in rows]


def get_report() -> dict[str, object]:
    init_db()
    with get_connection() as connection:
        totals = connection.execute(
            """
            SELECT type, COALESCE(SUM(amount), 0) AS total
            FROM transactions
            GROUP BY type
            """
        ).fetchall()
        by_category = connection.execute(
            """
            SELECT c.name AS category, COALESCE(SUM(t.amount), 0) AS total
            FROM transactions t
            JOIN categories c ON c.id = t.category_id
            WHERE t.type = 'expense'
            GROUP BY c.name
            ORDER BY total DESC
            """
        ).fetchall()

    income_total = 0.0
    expense_total = 0.0
    for row in totals:
        if row["type"] == "income":
            income_total = float(row["total"])
        elif row["type"] == "expense":
            expense_total = float(row["total"])

    return {
        "income_total": income_total,
        "expense_total": expense_total,
        "balance": income_total - expense_total,
        "expenses_by_category": [dict(row) for row in by_category],
    }


def list_regular_payments() -> list[dict[str, str]]:
    init_db()
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT
                rp.id,
                rp.title,
                rp.day_of_month,
                rp.amount,
                COALESCE(c.name, '') AS category,
                COALESCE(rp.last_paid_at, '') AS last_paid_at
            FROM regular_payments rp
            LEFT JOIN categories c ON c.id = rp.category_id
            WHERE rp.is_active = 1
            ORDER BY rp.day_of_month, rp.id
            """
        ).fetchall()

    result = []

    for row in rows:
        item = dict(row)
        item["is_paid_for_period"] = is_regular_payment_paid_for_period(
            int(item["day_of_month"]),
            item.get("last_paid_at"),
        )
        if item["title"]==CREDIT_PAYMENT_TITLE:
            with get_connection() as connection:
                item["is_paid_for_period"]=bool(connection.execute(
                    "SELECT 1 FROM regular_payment_expenses WHERE payment_id=? AND period=? AND confirmed=1",
                    (item["id"],datetime.now().strftime("%Y-%m"))).fetchone())
        result.append(item)

    return result


def add_regular_payment(
    title: str,
    day_of_month: int,
    amount: float | None,
    category_name: str | None,
) -> int:
    normalized_title = " ".join(title.strip().split())
    if not normalized_title:
        raise ValueError("Title is empty")
    if day_of_month < 1 or day_of_month > 31:
        raise ValueError("Day must be between 1 and 31")
    if amount is not None and amount <= 0:
        raise ValueError("Amount must be positive")

    category_id = None
    if category_name:
        category_id = find_category_id(category_name)
        if category_id is None:
            raise ValueError(f"Unknown category: {category_name}")

    init_db()
    with get_connection() as connection:
        cursor = connection.execute(
            """
            INSERT INTO regular_payments (title, day_of_month, amount, category_id)
            VALUES (?, ?, ?, ?)
            """,
            (normalized_title, day_of_month, amount, category_id),
        )
        connection.commit()
        return int(cursor.lastrowid)


def record_regular_expense(connection, payment_id: int, period: str, paid_date: date, *, planned_date=False):
    """Record a confirmed instalment once per payment/month, inside caller's transaction."""
    if date.fromisoformat(period+"-01").strftime("%Y-%m") != period or paid_date > datetime.now().date():
        raise ValueError("Некорректный период или дата оплаты")
    payment=connection.execute(
        """SELECT rp.*,c.name AS category FROM regular_payments rp JOIN categories c ON c.id=rp.category_id
           WHERE rp.id=? AND rp.is_active=1 AND c.is_active=1""",(payment_id,)).fetchone()
    if not payment or payment["title"]!=CREDIT_PAYMENT_TITLE or payment["category"]!="Кредит" or not payment["amount"] or payment["amount"]<=0:
        raise ValueError("Этот платёж не настроен для автоматического учёта расходов")
    existing=connection.execute("""
        SELECT e.transaction_id,t.id AS present FROM regular_payment_expenses e
        LEFT JOIN transactions t ON t.id=e.transaction_id WHERE e.payment_id=? AND e.period=?
    """,(payment_id,period)).fetchone()
    if existing:
        if existing["present"] is None:
            raise ValueError("Связанная операция удалена; требуется проверка")
        connection.execute("UPDATE regular_payment_expenses SET confirmed=1 WHERE payment_id=? AND period=?",(payment_id,period))
        return "existing",existing["transaction_id"]
    # Don't silently duplicate an existing payment imported or entered manually.
    month=period[5:7]+"."+period[:4]
    candidates=connection.execute("""SELECT id,amount,comment FROM transactions
        WHERE type='expense' AND category_id=? AND substr(operation_date,4)=?
        AND id NOT IN (SELECT transaction_id FROM regular_payment_expenses)""",(payment["category_id"],month)).fetchall()
    exact=[r for r in candidates if round(r["amount"]*100)==round(payment["amount"]*100)]
    possible=[r for r in candidates if "альфа" in (r["comment"] or "").casefold()]
    if exact or possible:
        if len(exact)!=1 or any(r["id"]!=exact[0]["id"] for r in possible) or not (
            "альфа" in (exact[0]["comment"] or "").casefold() or
            "ручное добавление: оплата кредита" in (exact[0]["comment"] or "").casefold()):
            raise ValueError("В этом месяце есть похожая операция по кредиту; проверь расходы вручную")
        tid=exact[0]["id"]; status="existing"
    else:
        note=f"Регулярный платёж: {payment['title']} | период {period} | подтверждено пользователем"
        if planned_date:note+=" | дата плановая"
        tid=connection.execute("""INSERT INTO transactions(type,amount,category_id,comment,operation_date)
          VALUES ('expense',?,?,?,?)""",(payment["amount"],payment["category_id"],note,paid_date.strftime("%d.%m.%Y"))).lastrowid
        status="created"
    connection.execute("INSERT INTO regular_payment_expenses(payment_id,period,transaction_id) VALUES (?,?,?)",(payment_id,period,tid))
    return status,tid


def mark_regular_paid(regular_payment_id: int, period: str | None=None) -> str | None:
    init_db()
    today=datetime.now().date()
    period=period or today.strftime("%Y-%m")
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row=connection.execute("SELECT title FROM regular_payments WHERE id=? AND is_active=1",(regular_payment_id,)).fetchone()
        if not row:return None
        status="marked"
        if row["title"]==CREDIT_PAYMENT_TITLE:
            if period!=today.strftime("%Y-%m"):
                # A reminder can be sent a few days before the next month starts.
                from datetime import timedelta
                if period!=(today+timedelta(days=7)).strftime("%Y-%m"):
                    raise ValueError("Кнопка относится к другому месяцу; проверь платёж вручную")
            status,_=record_regular_expense(connection,regular_payment_id,period,today)
        connection.execute("UPDATE regular_payments SET last_paid_at=CURRENT_TIMESTAMP WHERE id=?",(regular_payment_id,))
        return status



def list_classification_rules() -> list[dict[str, str]]:
    init_db()
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT
                cr.id,
                cr.keyword,
                c.name AS category
            FROM classification_rules cr
            JOIN categories c ON c.id = cr.category_id
            WHERE cr.is_active = 1
            ORDER BY cr.id
            """
        ).fetchall()

    return [dict(row) for row in rows]


def add_classification_rule(keyword: str, category_name: str) -> int | None:
    normalized_keyword = " ".join(keyword.strip().split())
    if not normalized_keyword:
        raise ValueError("Keyword is empty")

    category_id = find_category_id(category_name)
    if category_id is None:
        raise ValueError(f"Unknown category: {category_name}")

    init_db()
    with get_connection() as connection:
        try:
            cursor = connection.execute(
                """
                INSERT INTO classification_rules (keyword, category_id)
                VALUES (?, ?)
                """,
                (normalized_keyword, category_id),
            )
            connection.commit()
            return int(cursor.lastrowid)
        except sqlite3.IntegrityError:
            return None


def import_classification_rules_from_csv(csv_path: Path | None = None) -> dict[str, int]:
    path = csv_path or CLASSIFICATION_RULES_CSV_PATH
    if not path.exists():
        raise FileNotFoundError(f"Classification rules CSV not found: {path}")

    imported_count = 0
    skipped_count = 0

    init_db()
    with get_connection() as connection:
        connection.execute("DELETE FROM classification_rules")
        connection.execute("DELETE FROM sqlite_sequence WHERE name = 'classification_rules'")

        with path.open("r", encoding="utf-8-sig", newline="") as file:
            reader = csv.DictReader(file)
            required_columns = {"keyword", "category"}
            if not reader.fieldnames or not required_columns.issubset(set(reader.fieldnames)):
                raise ValueError("CSV must contain columns: keyword, category")

            for row in reader:
                keyword = " ".join((row.get("keyword") or "").strip().split())
                category = " ".join((row.get("category") or "").strip().split())
                if not keyword or not category:
                    skipped_count += 1
                    continue

                category_row = connection.execute(
                    "SELECT id FROM categories WHERE lower(name) = lower(?) AND is_active = 1",
                    (category,),
                ).fetchone()
                if category_row is None:
                    skipped_count += 1
                    continue

                connection.execute(
                    """
                    INSERT INTO classification_rules (keyword, category_id)
                    VALUES (?, ?)
                    """,
                    (keyword, category_row["id"]),
                )
                imported_count += 1

        connection.commit()

    return {
        "imported_count": imported_count,
        "skipped_count": skipped_count,
    }

def export_classification_rules_to_csv(csv_path: Path | None = None) -> dict[str, int | str]:
    path = csv_path or CLASSIFICATION_RULES_CSV_PATH
    path.parent.mkdir(parents=True, exist_ok=True)

    rules = list_classification_rules()

    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=["keyword", "category"])
        writer.writeheader()

        for rule in rules:
            writer.writerow(
                {
                    "keyword": rule["keyword"],
                    "category": rule["category"],
                }
            )

    return {
        "exported_count": len(rules),
        "path": str(path),
    }

def classify_text(text: str) -> str:
    normalized_text = text.lower()
    init_db()
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT cr.keyword, c.name AS category
            FROM classification_rules cr
            JOIN categories c ON c.id = cr.category_id
            WHERE cr.is_active = 1
            ORDER BY length(cr.keyword) DESC, cr.id
            """
        ).fetchall()

    for row in rows:
        if row["keyword"].lower() in normalized_text:
            return row["category"]

    return "Прочее"

def get_month_report(year: int, month: int) -> dict[str, object]:
    init_db()

    period_prefix = f"{month:02d}.{year}"

    with get_connection() as connection:
        totals = connection.execute(
            """
            SELECT type, COALESCE(SUM(amount), 0) AS total
            FROM transactions
            WHERE operation_date LIKE ?
            GROUP BY type
            """,
            (f"%.{period_prefix}",),
        ).fetchall()

        by_category = connection.execute(
            """
            SELECT c.name AS category, COALESCE(SUM(t.amount), 0) AS total
            FROM transactions t
            JOIN categories c ON c.id = t.category_id
            WHERE t.type = 'expense'
              AND t.operation_date LIKE ?
            GROUP BY c.name
            ORDER BY total DESC
            """,
            (f"%.{period_prefix}",),
        ).fetchall()

        income_by_category = connection.execute(
            """
            SELECT c.name AS category, COALESCE(SUM(t.amount), 0) AS total
            FROM transactions t
            JOIN categories c ON c.id = t.category_id
            WHERE t.type = 'income'
              AND t.operation_date LIKE ?
            GROUP BY c.name
            ORDER BY total DESC
            """,
            (f"%.{period_prefix}",),
        ).fetchall()

        by_source = connection.execute(
            """
            SELECT
                COALESCE(si.statement_type, CASE WHEN EXISTS(SELECT 1 FROM receipt_records rr WHERE rr.transaction_id=t.id) THEN 'receipt' ELSE 'manual' END) AS source,
                COALESCE(SUM(t.amount), 0) AS total
            FROM transactions t
            LEFT JOIN statement_imports si ON si.id = t.import_id
            WHERE t.type = 'expense'
              AND t.operation_date LIKE ?
            GROUP BY source
            ORDER BY total DESC
            """,
            (f"%.{period_prefix}",),
        ).fetchall()

    income_total = 0.0
    expense_total = 0.0

    for row in totals:
        if row["type"] == "income":
            income_total = float(row["total"])
        elif row["type"] == "expense":
            expense_total = float(row["total"])

    return {
        "year": year,
        "month": month,
        "income_total": income_total,
        "expense_total": expense_total,
        "balance": income_total - expense_total,
        "expenses_by_category": [dict(row) for row in by_category],
        "income_by_category": [dict(row) for row in income_by_category],
        "expenses_by_source": [dict(row) for row in by_source],
        
    }
def set_budget_limit(category_name: str, monthly_limit: float) -> bool:
    with get_connection() as connection:
        category = connection.execute(
            """
            SELECT id
            FROM categories
            WHERE lower(name)=lower(?)
              AND is_active=1
            """,
            (category_name,),
        ).fetchone()

        if category is None:
            return False

        connection.execute(
            """
            INSERT INTO budget_limits (
                category_id,
                monthly_limit
            )
            VALUES (?, ?)
            ON CONFLICT(category_id)
            DO UPDATE SET
                monthly_limit=excluded.monthly_limit,
                updated_at=CURRENT_TIMESTAMP
            """,
            (
                category["id"],
                monthly_limit,
            ),
        )

        connection.commit()

    return True
def get_budget_limits() -> list[dict]:
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT
                c.name AS category,
                b.monthly_limit
            FROM budget_limits b
            JOIN categories c
                ON c.id = b.category_id
            WHERE b.is_active=1
            ORDER BY c.name
            """
        ).fetchall()

    return [dict(row) for row in rows]
def get_budget_report(year: int, month: int) -> list[dict]:
    period_prefix = f"{month:02d}.{year}"

    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT
                c.name AS category,
                b.monthly_limit,
                COALESCE(SUM(t.amount),0) AS actual
            FROM budget_limits b
            JOIN categories c
                ON c.id=b.category_id
            LEFT JOIN transactions t
                ON t.category_id=c.id
               AND t.type='expense'
               AND t.operation_date LIKE ?
            WHERE b.is_active=1
            GROUP BY c.id,b.monthly_limit
            ORDER BY actual DESC
            """,
            (f"%.{period_prefix}",),
        ).fetchall()

    result = []

    for row in rows:
        actual = float(row["actual"])
        limit = float(row["monthly_limit"])

        result.append(
            {
                "category": row["category"],
                "limit": limit,
                "actual": actual,
                "delta": actual - limit,
                "percent": round((actual / limit) * 100, 1)
                if limit > 0
                else 0,
            }
        )

    return result
def check_budget_limits(year: int, month: int) -> list[dict]:
    report = get_budget_report(year, month)

    result = []

    for item in report:
        limit = float(item["limit"])
        actual = float(item["actual"])

        if limit <= 0:
            continue

        percent = round((actual / limit) * 100, 1)

        status = "green"

        if percent >= 100:
            status = "red"
        elif percent >= 80:
            status = "yellow"

        result.append(
            {
                "category": item["category"],
                "limit": limit,
                "actual": actual,
                "percent": percent,
                "status": status,
            }
        )

    result.sort(key=lambda x: x["percent"], reverse=True)

    return result
def delete_transaction(transaction_id: int) -> bool:
    init_db()

    with get_connection() as connection:
        # Keep the fiscal deduplication key after intentional deletion.
        if connection.execute("SELECT 1 FROM sqlite_master WHERE name='receipt_records'").fetchone():
            connection.execute("UPDATE receipt_records SET status='deleted',transaction_id=NULL,bank_import_id=NULL WHERE transaction_id=?",(transaction_id,))
        cursor = connection.execute(
            """
            DELETE FROM transactions
            WHERE id = ?
            """,
            (transaction_id,),
        )
        connection.commit()

    return cursor.rowcount > 0

def update_transaction_category(transaction_id: int, category_name: str) -> bool:
    init_db()

    with get_connection() as connection:
        category = connection.execute(
            """
            SELECT id
            FROM categories
            WHERE lower(name) = lower(?)
              AND is_active = 1
            """,
            (category_name,),
        ).fetchone()

        if category is None:
            raise ValueError(f"Unknown category: {category_name}")

        cursor = connection.execute(
            """
            UPDATE transactions
            SET category_id = ?
            WHERE id = ?
            """,
            (
                int(category["id"]),
                transaction_id,
            ),
        )

        connection.commit()

    return cursor.rowcount > 0

def create_database_backup() -> dict[str, object]:
    init_db()

    backup_dir = DB_PATH.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)

    created_at = datetime.now()
    timestamp = created_at.strftime("%Y%m%d_%H%M%S")
    backup_path = backup_dir / f"finance_assistant_{timestamp}.db"

    shutil.copy2(DB_PATH, backup_path)

    return {
        "path": str(backup_path),
        "file_name": backup_path.name,
        "size_bytes": backup_path.stat().st_size,
        "created_at": created_at.strftime("%Y-%m-%d %H:%M:%S"),
    }

def list_upcoming_regular_payments(days_ahead: int = 7) -> list[dict]:
    init_db()

    today = datetime.now().date()
    result = []

    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT
                rp.id,
                rp.title,
                rp.day_of_month,
                rp.amount,
                c.name AS category,
                rp.last_paid_at
            FROM regular_payments rp
            LEFT JOIN categories c
                ON c.id = rp.category_id
            WHERE rp.is_active = 1
            ORDER BY rp.day_of_month
            """
        ).fetchall()

    for row in rows:
        payment_day = int(row["day_of_month"])

        last_paid_raw = row["last_paid_at"]
        if last_paid_raw:
            try:
                last_paid_date = datetime.fromisoformat(last_paid_raw).date()
            except ValueError:
                last_paid_date = None
        else:
            last_paid_date = None

        year = today.year
        month = today.month

        try:
            due_date = today.replace(day=payment_day)
        except ValueError:
            continue

        if due_date < today:
            if month == 12:
                next_year = year + 1
                next_month = 1
            else:
                next_year = year
                next_month = month + 1

            try:
                due_date = due_date.replace(
                    year=next_year,
                    month=next_month,
                    day=payment_day,
                )
            except ValueError:
                continue

        if due_date.month == 1:
            previous_year = due_date.year - 1
            previous_month = 12
        else:
            previous_year = due_date.year
            previous_month = due_date.month - 1

        try:
            previous_due_date = due_date.replace(
                year=previous_year,
                month=previous_month,
                day=payment_day,
            )
        except ValueError:
            previous_due_date = None

        if last_paid_date is not None and previous_due_date is not None:
            if row["title"]!=CREDIT_PAYMENT_TITLE and previous_due_date <= last_paid_date <= due_date:
                continue
        if row["title"]==CREDIT_PAYMENT_TITLE:
            with get_connection() as connection:
                paid=connection.execute("SELECT 1 FROM regular_payment_expenses WHERE payment_id=? AND period=? AND confirmed=1",
                  (row["id"],due_date.strftime("%Y-%m"))).fetchone()
            if paid:continue

        days_left = (due_date - today).days

        if 0 <= days_left <= days_ahead:
            result.append(
                {
                    "id": row["id"],
                    "title": row["title"],
                    "day_of_month": row["day_of_month"],
                    "amount": row["amount"],
                    "category": row["category"],
                    "last_paid_at": row["last_paid_at"],
                    "due_date": due_date.strftime("%d.%m.%Y"),
                    "days_left": days_left,
                }
            )

    result.sort(key=lambda item: item["days_left"])
    return result

def is_regular_payment_paid_for_period(day_of_month: int, last_paid_at: str | None) -> bool:
    if not last_paid_at:
        return False

    today = datetime.now().date()

    try:
        last_paid_date = datetime.fromisoformat(last_paid_at).date()
    except ValueError:
        return False

    try:
        due_date = today.replace(day=day_of_month)
    except ValueError:
        return False

    if due_date < today:
        if today.month == 12:
            next_year = today.year + 1
            next_month = 1
        else:
            next_year = today.year
            next_month = today.month + 1

        try:
            due_date = due_date.replace(
                year=next_year,
                month=next_month,
                day=day_of_month,
            )
        except ValueError:
            return False

    if due_date.month == 1:
        previous_year = due_date.year - 1
        previous_month = 12
    else:
        previous_year = due_date.year
        previous_month = due_date.month - 1

    try:
        previous_due_date = due_date.replace(
            year=previous_year,
            month=previous_month,
            day=day_of_month,
        )
    except ValueError:
        return False

    return previous_due_date <= last_paid_date <= due_date

def mark_regular_unpaid(payment_id: int, period: str | None=None) -> str | None:
    init_db()
    period=period or datetime.now().strftime("%Y-%m")
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row=connection.execute("SELECT title FROM regular_payments WHERE id=? AND is_active=1",(payment_id,)).fetchone()
        if not row:return None
        connection.execute("UPDATE regular_payments SET last_paid_at=NULL WHERE id=?",(payment_id,))
        if row["title"]==CREDIT_PAYMENT_TITLE:
            changed=connection.execute("UPDATE regular_payment_expenses SET confirmed=0 WHERE payment_id=? AND period=?",(payment_id,period)).rowcount
            if changed:return "expense_kept"
        return "marked"
