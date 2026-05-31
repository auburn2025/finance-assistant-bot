from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

from bot.database import classify_text
from bot.pdf_parser import extract_text_from_pdf, get_latest_pdf

AMOUNT_RE = re.compile(r"([+\-–]\s?\d[\d\s\u00a0]*[,.]\d{2})\s?₽")
DATE_RE = re.compile(r"^\d{2}\.\d{2}\.\d{4}$")
OZON_DATETIME_RE = re.compile(r"^(\d{2}\.\d{2}\.\d{4})(?:\s+\d{2}:\d{2}:\d{2})?$")
TIME_RE = re.compile(r"^в\s+\d{2}:\d{2}$")
OZON_TIME_RE = re.compile(r"^\d{2}:\d{2}:\d{2}$")
CARD_RE = re.compile(r"^\*\d{4}$")
TBANK_CARD_RE = re.compile(r"^\d{4}$")
TBANK_ROW_RE = re.compile(
    r"^(?P<date>\d{2}\.\d{2}\.\d{4})\s+"
    r"(?P<description>.+?)\s+"
    r"(?P<card>(?:\d{4}|—|-))\s+"
    r"(?P<times>(?:\d{2}:\d{2}\s*){1,2})$"
)
TBANK_AMOUNT_IN_DESCRIPTION_RE = re.compile(
    r"(?P<description>.+?)\s+"
    r"(?P<amount>[+\-–]?\s?\d[\d\s\u00a0]*[,.]\d{2})\s?₽?$"
)
TBANK_NEGATIVE_DESCRIPTION_PREFIXES = (
    "Оплата ",
    "Плата ",
    "Погашение ",
    "Списание ",
    "Перевод ",
)
TBANK_POSITIVE_DESCRIPTION_PREFIXES = (
    "Пополнение",
    "Возврат",
    "Зачисление",
)
PAGE_NOISE_PREFIXES = (
    "Выписка по договору",
    "Исх. №",
    "Дата ",
    "АО «Яндекс Банк»",
    "ООО «ОЗОН Банк»",
    "TBANK.RU",
    "Справка о движении средств",
    "Адрес места жительства",
    "О продукте",
    "Номер договора",
    "Номер лицевого счета",
    "Сумма доступного остатка",
    "Движение средств за период",
    "Дата списания",
    "Сумма операции в валюте карты",
    "Описание",
    "Номер карты",
    "сообщает, что",
    "между Вами",
    "№ К",
    "«Банковский счёт»",
    "Семенов ",
    "Дата рождения",
    "Паспорт РФ",
    "В рамках Договора",
    "408178",
    "Номер счёта",
    "Описание операции",
    "операции",
    "МСК",
    "обработки",
    "Карта",
    "Сумма в валюте",
    "Договора",
    "Входящий остаток",
    "Исходящий остаток",
    "Страница ",
    "Продолжение на следующей странице",
)
TRANSFER_MARKERS = (
    "Перевод между счетами одного клиента",
    "Исходящий перевод СБП",
    "Входящий перевод",
    "Входящий остаток",
    "Исходящий остаток",
    "Пополнение. Система быстрых платежей",
    "Пополнение Система быстрых платежей",
    "Перевод ",
    "через СБП",
)
REFUND_MARKERS = ("Возврат оплаты", "Возврат")
OZON_PAYMENT_MARKER = "Оплата товаров/услуг на Платформе Ozon"


@dataclass(frozen=True)
class ParsedOperation:
    description: str
    operation_date: str
    amount: float
    raw_amount: str
    category: str
    is_expense: bool
    is_excluded: bool
    exclude_reason: str | None = None


def parse_rub_amount(raw_value: str) -> float:
    normalized = (
        raw_value.replace("–", "-")
        .replace(" ", "")
        .replace("\u00a0", "")
        .replace(",", ".")
    )
    return float(normalized)


def is_noise_line(line: str) -> bool:
    if not line:
        return True
    if DATE_RE.match(line) or TIME_RE.match(line) or OZON_TIME_RE.match(line) or CARD_RE.match(line):
        return True
    return any(line.startswith(prefix) for prefix in PAGE_NOISE_PREFIXES)


def clean_description(lines: list[str]) -> str:
    useful = [line.strip() for line in lines if not is_noise_line(line.strip())]
    description = " ".join(useful)
    description = re.sub(r"\s+", " ", description).strip()
    return description


def is_transfer(description: str) -> bool:
    return any(marker.lower() in description.lower() for marker in TRANSFER_MARKERS)


def is_refund(description: str) -> bool:
    return any(marker.lower() in description.lower() for marker in REFUND_MARKERS)


def parse_yandex_statement_text(text: str) -> list[ParsedOperation]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    operations: list[ParsedOperation] = []
    current_description_lines: list[str] = []
    current_date: str | None = None

    for line in lines:
        if DATE_RE.match(line) and current_date is None:
            current_date = line
            continue

        amount_matches = AMOUNT_RE.findall(line)
        if amount_matches:
            raw_amount = amount_matches[-1]
            amount = parse_rub_amount(raw_amount)
            description = clean_description(current_description_lines)

            if description:
                excluded = False
                reason = None
                if is_transfer(description):
                    excluded = True
                    reason = "transfer"
                elif is_refund(description):
                    excluded = True
                    reason = "refund"

                is_expense = amount < 0 and not excluded
                category = classify_text(description) if is_expense else "Прочее"

                operations.append(
                    ParsedOperation(
                        description=description,
                        operation_date=current_date or "",
                        amount=abs(amount),
                        raw_amount=raw_amount,
                        category=category,
                        is_expense=is_expense,
                        is_excluded=excluded or amount > 0,
                        exclude_reason=reason or ("income_or_topup" if amount > 0 else None),
                    )
                )

            current_description_lines = []
            current_date = None
            continue

        current_description_lines.append(line)

    return operations


def parse_ozon_statement_text(text: str) -> list[ParsedOperation]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    operations: list[ParsedOperation] = []
    index = 0

    while index < len(lines):
        match = OZON_DATETIME_RE.match(lines[index])
        if not match:
            index += 1
            continue

        operation_date = match.group(1)
        block: list[str] = []
        index += 1

        while index < len(lines) and not OZON_DATETIME_RE.match(lines[index]):
            block.append(lines[index])
            index += 1

        amount_lines = [line for line in block if AMOUNT_RE.search(line)]
        if not amount_lines:
            continue

        raw_amount = AMOUNT_RE.findall(amount_lines[0])[-1]
        amount = parse_rub_amount(raw_amount)
        description_lines = [line for line in block if not AMOUNT_RE.search(line)]
        description = clean_description(description_lines)
        if not description:
            continue

        excluded = False
        reason = None
        if is_transfer(description):
            excluded = True
            reason = "transfer"
        elif is_refund(description):
            excluded = True
            reason = "refund"

        is_expense = amount < 0 and not excluded
        if is_expense and OZON_PAYMENT_MARKER.lower() in description.lower():
            category = "Маркетплейсы"
        else:
            category = classify_text(description) if is_expense else "Прочее"

        operations.append(
            ParsedOperation(
                description=description,
                operation_date=operation_date,
                amount=abs(amount),
                raw_amount=raw_amount,
                category=category,
                is_expense=is_expense,
                is_excluded=excluded or amount > 0,
                exclude_reason=reason or ("income_or_topup" if amount > 0 else None),
            )
        )

    return operations


def normalize_tbank_amount(description: str, raw_amount: str) -> float:
    amount = abs(parse_rub_amount(raw_amount))
    lowered = description.lower()

    if raw_amount.strip().startswith(("-", "–")):
        return -amount
    if raw_amount.strip().startswith("+"):
        return amount
    if any(lowered.startswith(prefix.lower()) for prefix in TBANK_POSITIVE_DESCRIPTION_PREFIXES):
        return amount
    if any(lowered.startswith(prefix.lower()) for prefix in TBANK_NEGATIVE_DESCRIPTION_PREFIXES):
        return -amount
    return -amount


def clean_tbank_description(description: str) -> str:
    description = re.sub(r"\s+", " ", description).strip()
    for prefix in PAGE_NOISE_PREFIXES:
        if description.startswith(prefix):
            description = description.removeprefix(prefix).strip()
    return description


def parse_tbank_statement_text(text: str) -> list[ParsedOperation]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    operations: list[ParsedOperation] = []

    for line in lines:
        row_match = TBANK_ROW_RE.match(line)
        if not row_match:
            continue

        operation_date = row_match.group("date")
        description_with_amount = clean_tbank_description(row_match.group("description"))
        amount_match = TBANK_AMOUNT_IN_DESCRIPTION_RE.match(description_with_amount)
        if not amount_match:
            continue

        description = clean_tbank_description(amount_match.group("description"))
        raw_amount = amount_match.group("amount")
        if not description:
            continue

        amount = normalize_tbank_amount(description, raw_amount)
        excluded = False
        reason = None
        if is_transfer(description):
            excluded = True
            reason = "transfer"
        elif is_refund(description):
            excluded = True
            reason = "refund"

        is_expense = amount < 0 and not excluded
        category = classify_text(description) if is_expense else "Прочее"

        operations.append(
            ParsedOperation(
                description=description,
                operation_date=operation_date,
                amount=abs(amount),
                raw_amount=raw_amount,
                category=category,
                is_expense=is_expense,
                is_excluded=excluded or amount > 0,
                exclude_reason=reason or ("income_or_topup" if amount > 0 else None),
            )
        )

    return operations


def detect_statement_type(text: str) -> str:
    lowered = text.lower()
    if "ооо «озон банк»" in lowered or "платформе ozon" in lowered:
        return "ozon"
    if "tbank.ru" in lowered or "справка о движении средств" in lowered or "номер лицевого счета" in lowered:
        return "tbank"
    return "yandex"


def parse_statement_text(text: str) -> list[ParsedOperation]:
    statement_type = detect_statement_type(text)
    if statement_type == "ozon":
        return parse_ozon_statement_text(text)
    if statement_type == "tbank":
        return parse_tbank_statement_text(text)
    return parse_yandex_statement_text(text)


def build_statement_preview(max_operations: int = 12) -> dict[str, object]:
    pdf_path = get_latest_pdf()
    if pdf_path is None:
        raise FileNotFoundError("No uploaded PDF files found")

    text = extract_text_from_pdf(pdf_path)
    operations = parse_statement_text(text)
    expense_operations = [operation for operation in operations if operation.is_expense]
    excluded_operations = [operation for operation in operations if operation.is_excluded]

    totals_by_category: dict[str, float] = defaultdict(float)
    for operation in expense_operations:
        totals_by_category[operation.category] += operation.amount

    sorted_totals = sorted(totals_by_category.items(), key=lambda item: item[1], reverse=True)

    return {
        "file_name": pdf_path.name,
        "statement_type": detect_statement_type(text),
        "all_count": len(operations),
        "expense_count": len(expense_operations),
        "excluded_count": len(excluded_operations),
        "total_expense": sum(operation.amount for operation in expense_operations),
        "totals_by_category": sorted_totals,
        "sample_operations": expense_operations[:max_operations],
    }
