"""Client-side checks, only for a nicer experience (instant feedback).

The server repeats every check; these rules mirror backend/layer/python/common/validation.py.
Each function returns an error message, or None when the value is fine.
"""

import datetime as dt
import re
from decimal import Decimal, InvalidOperation

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
_PHONE_RE = re.compile(r"^\+?[0-9]{7,14}$")
_EXPIRY_RE = re.compile(r"^(0[1-9]|1[0-2])/([0-9]{2})$")


def name(value: str) -> str | None:
    if not 2 <= len(value.strip()) <= 80:
        return "Name must be between 2 and 80 characters."
    return None


def email(value: str) -> str | None:
    value = value.strip()
    if not value:
        return "Email is required."
    if len(value) > 100 or not _EMAIL_RE.fullmatch(value):
        return "Enter a valid email address."
    return None


def phone(value: str) -> str | None:
    cleaned = re.sub(r"[\s\-()]", "", value)
    if cleaned and not _PHONE_RE.fullmatch(cleaned):
        return "Phone must have 7 to 14 digits (an optional + at the start)."
    return None


def password(value: str) -> str | None:
    if not 8 <= len(value) <= 128:
        return "Password must be between 8 and 128 characters."
    if not (re.search(r"[A-Za-z]", value) and re.search(r"[0-9]", value)):
        return "Password must contain at least one letter and one number."
    return None


def store_name(value: str) -> str | None:
    if not 2 <= len(value.strip()) <= 60:
        return "Store name must be between 2 and 60 characters."
    return None


def store_description(value: str) -> str | None:
    if len(value.strip()) > 2000:
        return "Store description can be at most 2000 characters."
    return None


def required_text(value: str, label: str, maximum: int) -> str | None:
    length = len(value.strip())
    if not length:
        return f"{label} is required."
    if length > maximum:
        return f"{label} can be at most {maximum} characters."
    return None


def normalize_card_number(value: str) -> str:
    """Strip visual separators so users can paste a formatted number."""
    return re.sub(r"[\s-]", "", value)


def card_number(value: str) -> str | None:
    value = normalize_card_number(value)
    if not value.isdigit() or not 13 <= len(value) <= 19:
        return "Card number must contain 13 to 19 digits."
    total = 0
    parity = len(value) % 2
    for index, character in enumerate(value):
        digit = int(character)
        if index % 2 == parity:
            digit = digit * 2 - 9 if digit > 4 else digit * 2
        total += digit
    if total % 10:
        return "Card number is invalid."
    return None


def normalize_expiry(value: str) -> str:
    value = value.strip().replace("\\", "/").replace("-", "/")
    if re.fullmatch(r"[0-9]{4}", value):
        value = f"{value[:2]}/{value[2:]}"
    return value


def expiry(value: str) -> str | None:
    match = _EXPIRY_RE.fullmatch(normalize_expiry(value))
    if not match:
        return "Expiry must use MM/YY."
    month, short_year = int(match.group(1)), int(match.group(2))
    today = dt.datetime.now(dt.timezone.utc)
    if (2000 + short_year, month) < (today.year, today.month):
        return "Card has expired."
    return None


def cvv(value: str) -> str | None:
    if not value.isdigit() or len(value) not in (3, 4):
        return "CVV must contain 3 or 4 digits."
    return None


# ---------- seller products ----------

MAX_PRICE = Decimal("99999999.99")


def product_name(value: str) -> str | None:
    if not 1 <= len(value.strip()) <= 120:
        return "Name must be between 1 and 120 characters."
    return None


def price(value: str) -> str | None:
    try:
        amount = Decimal(value.strip())
    except (InvalidOperation, ValueError):
        return "Enter a price such as 250.50."
    if not amount.is_finite() or amount <= 0 or amount > MAX_PRICE or amount.as_tuple().exponent < -2:
        return "Price must be greater than 0, at most 99,999,999.99, with up to 2 decimals."
    return None


def stock(value) -> str | None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100000:
        return "Stock must be a whole number between 0 and 100000."
    return None


def product_description(value: str) -> str | None:
    if len(value.strip()) > 5000:
        return "Description can be at most 5000 characters."
    return None
