"""Indian localisation helpers: GSTIN validation, phone/PIN formats, financial year, money rounding."""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

_GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
_GSTIN_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_PHONE_RE = re.compile(r"^(?:\+91|91|0)?([6-9][0-9]{9})$")
_PIN_RE = re.compile(r"^[1-9][0-9]{5}$")

PAISA = Decimal("0.01")


def gstin_checksum(first14: str) -> str:
    total = 0
    for i, ch in enumerate(first14):
        product = _GSTIN_CHARS.index(ch) * (1 if i % 2 == 0 else 2)
        total += product // 36 + product % 36
    return _GSTIN_CHARS[(36 - total % 36) % 36]


def is_valid_gstin(value: str) -> bool:
    value = value.strip().upper()
    if not _GSTIN_RE.match(value):
        return False
    return gstin_checksum(value[:14]) == value[14]


def normalize_phone(value: str) -> str:
    """Return the 10-digit Indian mobile number or raise ValueError."""
    digits = re.sub(r"[\s\-()]", "", value)
    match = _PHONE_RE.match(digits)
    if not match:
        raise ValueError("Enter a valid 10-digit Indian mobile number")
    return match.group(1)


def is_valid_pincode(value: str) -> bool:
    return bool(_PIN_RE.match(value))


def financial_year(on: date) -> str:
    """Indian FY label, April-March: 2026-12-13 -> '2026-27'."""
    start = on.year if on.month >= 4 else on.year - 1
    return f"{start}-{str(start + 1)[-2:]}"


def local_date(dt: datetime, tz: str = "Asia/Kolkata") -> date:
    return dt.astimezone(ZoneInfo(tz)).date()


def money(value: Decimal | int | float | str) -> Decimal:
    return Decimal(str(value)).quantize(PAISA, rounding=ROUND_HALF_UP)
