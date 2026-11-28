"""Small mock payment gateway used by account and checkout features.

This module never stores or logs full card numbers or CVVs. It only returns
the opaque token and display-safe card metadata needed by the application.
"""

import datetime as dt
import re
import secrets

from .errors import ValidationError

_NUMBER_RE = re.compile(r"^[0-9]{13,19}$")
_EXPIRY_RE = re.compile(r"^(0[1-9]|1[0-2])/([0-9]{2})$")
_CVV_RE = re.compile(r"^[0-9]{3,4}$")


def _passes_luhn(number: str) -> bool:
    total = 0
    parity = len(number) % 2
    for index, character in enumerate(number):
        digit = int(character)
        if index % 2 == parity:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def _brand(number: str) -> str:
    if number.startswith("4"):
        return "Visa"
    if len(number) >= 2 and 51 <= int(number[:2]) <= 55:
        return "Mastercard"
    if number.startswith(("34", "37")):
        return "Amex"
    return "Card"


def tokenize_card(number: str, expiry: str, cvv: str) -> dict:
    """Validate and tokenise card details, returning only safe metadata."""
    if not isinstance(number, str) or not _NUMBER_RE.fullmatch(number) or not _passes_luhn(number):
        raise ValidationError("Card number is invalid", "number")

    match = _EXPIRY_RE.fullmatch(expiry) if isinstance(expiry, str) else None
    if match is None:
        raise ValidationError("Expiry must use MM/YY", "expiry")
    month, short_year = int(match.group(1)), int(match.group(2))
    today = dt.datetime.now(dt.timezone.utc).date()
    if (2000 + short_year, month) < (today.year, today.month):
        raise ValidationError("Card has expired", "expiry")

    if not isinstance(cvv, str) or not _CVV_RE.fullmatch(cvv):
        raise ValidationError("CVV must contain 3 or 4 digits", "cvv")

    return {
        "token": "tok_" + secrets.token_hex(16),
        "last4": number[-4:],
        "brand": _brand(number),
    }
