"""Tests for safe card tokenisation."""

import datetime as dt

import pytest

from common.errors import ValidationError
from common.mock_gateway import charge_saved_card, tokenize_card


@pytest.mark.parametrize("number, brand", [
    ("4111111111111111", "Visa"),
    ("5555555555554444", "Mastercard"),
    ("378282246310005", "Amex"),
    ("6011111111111117", "Card"),
])
def test_tokenises_valid_cards_without_sensitive_data(number, brand):
    future = f"12/{(dt.datetime.now(dt.timezone.utc).year + 1) % 100:02d}"
    result = tokenize_card(number, future, "123")
    assert result["brand"] == brand
    assert result["last4"] == number[-4:]
    assert result["token"].startswith("tok_") and len(result["token"]) == 36
    assert set(result) == {"token", "last4", "brand"}
    assert number not in repr(result)


@pytest.mark.parametrize("number", ["4111111111111112", "123", "x" * 16])
def test_rejects_bad_card_numbers(number):
    with pytest.raises(ValidationError) as exc:
        tokenize_card(number, "12/99", "123")
    assert exc.value.field == "number"


@pytest.mark.parametrize("number", ["4111111111111111", "4111 1111 1111 1111", "4111-1111-1111-1111"])
def test_accepts_formatted_card_numbers(number):
    result = tokenize_card(number, "12/99", "123")
    assert result["brand"] == "Visa" and result["last4"] == "1111"


@pytest.mark.parametrize("expiry", ["1299", "12\\99", "12-99"])
def test_normalizes_common_expiry_formats(expiry):
    result = tokenize_card("4111111111111111", expiry, "123")
    assert result["brand"] == "Visa"


@pytest.mark.parametrize("expiry", ["00/30", "13/30", "1/30", "01/00", "text"])
def test_rejects_bad_or_expired_dates(expiry):
    with pytest.raises(ValidationError) as exc:
        tokenize_card("4111111111111111", expiry, "123")
    assert exc.value.field == "expiry"


@pytest.mark.parametrize("cvv", ["12", "12345", "12x", 123])
def test_rejects_bad_cvv(cvv):
    with pytest.raises(ValidationError) as exc:
        tokenize_card("4111111111111111", "12/99", cvv)
    assert exc.value.field == "cvv"


# ---------- charges ----------

def test_charge_approves_a_saved_card():
    result = charge_saved_card("tok_" + "a" * 32, "1111")
    assert result["approved"] is True and result["reference"].startswith("demo_")


@pytest.mark.parametrize("token, last4", [
    ("tok_" + "a" * 32, "0002"),     # the documented "declined" test card
    ("not-a-token", "1111"),
    (None, "1111"),
])
def test_charge_declines(token, last4):
    result = charge_saved_card(token, last4)
    assert result["approved"] is False and result["reference"].startswith("demo_")


def test_declined_test_card_can_be_saved_then_is_declined():
    card = tokenize_card("4000000000000002", "12/99", "123")
    assert charge_saved_card(card["token"], card["last4"])["approved"] is False
