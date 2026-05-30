from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from bot.database import classify_text
from bot.pdf_parser import extract_text_from_pdf, get_latest_pdf

AMOUNT_RE = re.compile(r"([+\-–]\s?\d[\d\s\u00a0]*,\d{2})\s?₽")
DATE_RE = re.compile(r"^\d{2}\.\d{2}\.\d{4}$")
TIME_RE = re.compile(r"^в\s+\d{2}:\d{2}$")
CARD_RE = re.compile(r"^\*\d{4}$")
PAGE_NOISE_PREFIXES = (
    "Выписка по договору",
    "Исх. №",
    "Дата ",
    "АО «Яндекс Банк»",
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
)
REFUND_MARKERS = (
    "Возврат оплаты",
)
PAYMENT_MARKERS = (
    "Оплата Сбер QR",
    "Оплата СБП QR",
    "Оплата товаров и услуг",
)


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
    if DATE_RE.match(line) or TIME_RE.match(line) or CARD_RE.match(line):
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


def is_payment(description: str) -> bool:
    return any(marker.lower() in description.lower() for marker in PAYMENT_MARKERS)


def parse_statement_text(text: str) -> list[ParsedOperation]:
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
        "all_count": len(operations),
        "expense_count": len(expense_operations),
        "excluded_count": len(excluded_operations),
        "total_expense": sum(operation.amount for operation in expense_operations),
        "totals_by_category": sorted_totals,
        "sample_operations": expense_operations[:max_operations],
    }
