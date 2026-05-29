from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from bot.database import list_regular_payments

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CREDENTIALS_PATH = PROJECT_ROOT / "credentials.json"
TOKEN_PATH = PROJECT_ROOT / "token.json"
CALENDAR_NAME = "Финансы"
TIME_ZONE = "Europe/Berlin"
SCOPES = ["https://www.googleapis.com/auth/calendar"]


def get_calendar_service() -> Any:
    credentials = None

    if TOKEN_PATH.exists():
        credentials = Credentials.from_authorized_user_file(str(TOKEN_PATH), SCOPES)

    if not credentials or not credentials.valid:
        if credentials and credentials.expired and credentials.refresh_token:
            credentials.refresh(Request())
        else:
            if not CREDENTIALS_PATH.exists():
                raise FileNotFoundError(
                    f"credentials.json not found: {CREDENTIALS_PATH}"
                )
            flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_PATH), SCOPES)
            credentials = flow.run_local_server(port=0)

        TOKEN_PATH.write_text(credentials.to_json(), encoding="utf-8")

    return build("calendar", "v3", credentials=credentials)


def get_or_create_finance_calendar(service: Any) -> str:
    calendars = service.calendarList().list().execute().get("items", [])
    for calendar in calendars:
        if calendar.get("summary") == CALENDAR_NAME:
            return calendar["id"]

    created = service.calendars().insert(
        body={
            "summary": CALENDAR_NAME,
            "timeZone": TIME_ZONE,
        }
    ).execute()
    return created["id"]


def build_monthly_event(payment: dict[str, Any]) -> dict[str, Any]:
    day = int(payment["day_of_month"])
    title = payment["title"]
    amount = payment.get("amount")
    category = payment.get("category") or "без категории"

    description_lines = [
        "Создано Finance Assistant Bot.",
        f"Категория: {category}",
    ]
    if amount is not None:
        description_lines.append(f"Сумма: {float(amount):.2f} RUB")

    start_date = datetime(2026, 1, min(day, 28), 9, 0, 0)
    end_date = start_date + timedelta(minutes=30)

    return {
        "summary": title,
        "description": "\n".join(description_lines),
        "start": {
            "dateTime": start_date.isoformat(),
            "timeZone": TIME_ZONE,
        },
        "end": {
            "dateTime": end_date.isoformat(),
            "timeZone": TIME_ZONE,
        },
        "recurrence": [
            f"RRULE:FREQ=MONTHLY;BYMONTHDAY={day}"
        ],
        "reminders": {
            "useDefault": False,
            "overrides": [
                {"method": "popup", "minutes": 60},
                {"method": "popup", "minutes": 24 * 60},
            ],
        },
    }


def sync_regular_payments_to_calendar() -> dict[str, int | str]:
    service = get_calendar_service()
    calendar_id = get_or_create_finance_calendar(service)
    payments = list_regular_payments()

    created_count = 0
    for payment in payments:
        event = build_monthly_event(payment)
        service.events().insert(calendarId=calendar_id, body=event).execute()
        created_count += 1

    return {
        "calendar_id": calendar_id,
        "calendar_name": CALENDAR_NAME,
        "created_count": created_count,
    }
