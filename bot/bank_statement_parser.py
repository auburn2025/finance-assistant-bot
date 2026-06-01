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
TBANK_CARD_RE = re.compile(r"^(?:\d{4}|—|-)$")
TBANK_TIME_RE = re.compile(r"^\d{2}:\d{2}$")
PAGE_NOISE_PREFIXES = (
    "Выписка по договору",
    "Исх. №",
    "Дата ",
    "АО «Яндекс Банк»",
    "ООО «ОЗОН Банк»",
    "АКЦИОНЕРНОЕ ОБЩЕСТВО «ТБАНК»",
    "РОССИЯ,",
    "ТЕЛ.:",
    "TBANK.RU",
    "Справка о движении средств",
    "Адрес места жительства",
    "О продукте",
    "Дата заключения договора",
    "Номер договора",
    "Номер лицевого счета",
    "Сумма доступного остатка",
    "Движение средств за период",
    "Дата и время",
    "Дата списания",
    "Сумма в валюте",
    "Сумма операции",
    "в валюте карты",
    "Описание",
    "Описание операции",
    "Номер",
    "Номер карты",
    "карты",
    "Пополнения:",
    "Расходы:",
    "С уважением",
    "Руководитель",
    "АО «ТБанк»",
    "БИК ",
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
    "операции",
    "МСК",
    "обработки",
    "Карта",
    "Договора",
    "Входящий остаток",
    "Исходящий остаток",
    "Страница ",
    "Продолжение на следующей странице",
    "Файл содержит две выписки",
    "За период с",
    "после открытия Банковского счёта",
    "до открытия Банковского счёта",
    "№ Э",
    "№ К",
    "«Счёт ЭДС»",
    "ЭСП",
)
TRANSFER_MARKERS = (
    "Перевод между счетами одного клиента",
    "Исходящий перевод СБП",
    "Входящий перевод",
    "Входящий остаток",
    "Исходящий остаток",
    "Пополнение. Система быстрых платежей",
    "Пополнение Система быстрых платежей",
    "Внесение наличных через банкомат",
    "Внутрибанковский перевод",
    "Перевод ",
    "через СБП",
    "Яндекс Банк",
    "Яндекс Банк",
    "Яндекс Банк",    
    "«Счёт ЭДС»",
    "ЭСП",
    "Перенос денежных средств с ЭДС",
    "Перенос денежных средств",

)
REFUND_MARKERS = ("Возврат оплаты", "Возврат")
OZON_PAYMENT_MARKER = "Оплата товаров/услуг на Платформе Ozon"
TBANK_MISC_PATTERNS = (
    "_QR",
    "P_QR",
    "IP ",
    "ИП ",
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
        .replace("₽", "")
        .replace(" ", "")
        .replace("\u00a0", "")
        .replace(",", ".")
        .strip()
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
    lowered = description.lower()
    normalized = re.sub(r"\s+", " ", lowered).strip()

    if "перенос денежных средств" in normalized:
        return True

    return any(marker.lower() in normalized for marker in TRANSFER_MARKERS)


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


def clean_tbank_description(lines: list[str]) -> str:
    description = clean_description(lines)
    description = re.sub(r"\s+", " ", description).strip()
    return description


def classify_tbank_description(description: str) -> str:
    category = classify_text(description)

    if category != "Прочее":
        return category

    return "Прочее"


def parse_tbank_statement_text(text: str) -> list[ParsedOperation]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    operations: list[ParsedOperation] = []
    index = 0

    while index < len(lines):
        if not DATE_RE.match(lines[index]):
            index += 1
            continue

        operation_date = lines[index]
        if index + 5 >= len(lines):
            index += 1
            continue

        operation_time = lines[index + 1]
        settlement_date = lines[index + 2]
        settlement_time = lines[index + 3]
        operation_amount_raw = lines[index + 4]
        card_amount_raw = lines[index + 5]

        if not (
            TBANK_TIME_RE.match(operation_time)
            and DATE_RE.match(settlement_date)
            and TBANK_TIME_RE.match(settlement_time)
            and AMOUNT_RE.fullmatch(operation_amount_raw)
            and AMOUNT_RE.fullmatch(card_amount_raw)
        ):
            index += 1
            continue

        description_lines: list[str] = []
        index += 6
        while index < len(lines):
            line = lines[index]
            if DATE_RE.match(line):
                break
            if TBANK_CARD_RE.match(line):
                index += 1
                break
            if not is_noise_line(line):
                description_lines.append(line)
            index += 1

        description = clean_tbank_description(description_lines)
        if not description:
            continue

        amount = parse_rub_amount(card_amount_raw)
        excluded = False
        reason = None
        if is_transfer(description):
            excluded = True
            reason = "transfer"
        elif is_refund(description):
            excluded = True
            reason = "refund"

        is_expense = amount < 0 and not excluded
        category = classify_tbank_description(description) if is_expense else "Прочее"

        operations.append(
            ParsedOperation(
                description=description,
                operation_date=settlement_date,
                amount=abs(amount),
                raw_amount=card_amount_raw,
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
    if "tbank.ru" in lowered or "ао «тбанк»" in lowered or "справка о движении средств" in lowered:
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
