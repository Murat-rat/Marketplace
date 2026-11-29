"""Account Lambda: profile, saved addresses and tokenised cards."""

from common import db, validation
from common.auth_jwt import require_auth
from common.errors import Conflict, NotFound, ValidationError
from common.http import make_handler, parse_body
from common.mock_gateway import normalize_card_number, normalize_expiry, tokenize_card

import repository as repo

MAX_ADDRESSES = 10
MAX_ACTIVE_CARDS = 5


def _nonempty(body: dict) -> None:
    if not body:
        raise ValidationError("At least one field is required")


def _boolean(body: dict, field: str, *, default=None):
    value = body.get(field, default)
    if not isinstance(value, bool):
        raise ValidationError(f"'{field}' must be true or false", field)
    return value


def _profile_payload(row: dict) -> dict:
    return {
        "name": row["name"],
        "email": row["email"],
        "phone": row["phone"],
        "seller": {"store_name": row["store_name"]} if row.get("store_name") else None,
    }


def get_account(event):
    principal = require_auth(event)
    with db.transaction(db.CORE) as cur:
        row = repo.get_profile(cur, principal.user_id)
    if row is None:
        raise NotFound("Account not found")
    return 200, _profile_payload(row)


def patch_account(event):
    principal = require_auth(event)
    body = parse_body(event, {"name", "phone"})
    _nonempty(body)
    changes = {}
    if "name" in body:
        changes["name"] = validation.string(body, "name", min_len=2, max_len=80)
    if "phone" in body:
        changes["phone"] = validation.phone(body, required=False)
    with db.transaction(db.CORE) as cur:
        if repo.get_profile(cur, principal.user_id) is None:
            raise NotFound("Account not found")
        repo.update_profile(cur, principal.user_id, **changes)
        row = repo.get_profile(cur, principal.user_id)
    return 200, _profile_payload(row)


def get_addresses(event):
    principal = require_auth(event)
    with db.transaction(db.CORE) as cur:
        rows = repo.list_addresses(cur, principal.user_id)
    return 200, {"addresses": rows}


def _address_values(body: dict, *, partial: bool) -> dict:
    values = {}
    for field, maximum in (("address_line", 255), ("city", 60), ("postal_code", 10)):
        if not partial or field in body:
            values[field] = validation.string(body, field, max_len=maximum)
    if not partial or "label" in body:
        values["label"] = validation.string(body, "label", max_len=30, required=False)
    if "is_default" in body:
        values["is_default"] = _boolean(body, "is_default")
    elif not partial:
        values["is_default"] = False
    return values


def post_address(event):
    principal = require_auth(event)
    body = parse_body(event, {"label", "address_line", "city", "postal_code", "is_default"})
    values = _address_values(body, partial=False)
    with db.transaction(db.CORE) as cur:
        if repo.lock_addresses(cur, principal.user_id) >= MAX_ADDRESSES:
            raise Conflict(f"You can save up to {MAX_ADDRESSES} addresses")
        if values["is_default"]:
            repo.clear_default_addresses(cur, principal.user_id)
        address_id = repo.insert_address(cur, principal.user_id, **values)
        row = repo.get_address(cur, principal.user_id, address_id)
    return 201, row


def patch_address(event):
    principal = require_auth(event)
    address_id = validation.path_id(event, "id")
    body = parse_body(event, {"label", "address_line", "city", "postal_code", "is_default"})
    _nonempty(body)
    changes = _address_values(body, partial=True)
    with db.transaction(db.CORE) as cur:
        if repo.get_address(cur, principal.user_id, address_id) is None:
            raise NotFound("Address not found")
        if changes.get("is_default") is True:
            repo.clear_default_addresses(cur, principal.user_id)
        repo.update_address(cur, principal.user_id, address_id, changes)
        row = repo.get_address(cur, principal.user_id, address_id)
    return 200, row


def delete_address(event):
    principal = require_auth(event)
    address_id = validation.path_id(event, "id")
    with db.transaction(db.CORE) as cur:
        if not repo.delete_address(cur, principal.user_id, address_id):
            raise NotFound("Address not found")
    return 200, {"id": address_id, "removed": True}


def get_cards(event):
    principal = require_auth(event)
    with db.transaction(db.SECURE) as cur:
        rows = repo.list_cards(cur, principal.user_id)
    return 200, {"cards": rows}


def post_card(event):
    principal = require_auth(event)
    body = parse_body(event, {"holder_name", "number", "expiry", "cvv"})
    holder_name = validation.string(body, "holder_name", min_len=2, max_len=60)
    number = validation.string(body, "number", min_len=13, max_len=23)
    number = normalize_card_number(number)
    expiry = validation.string(body, "expiry", min_len=4, max_len=5)
    expiry = normalize_expiry(expiry)
    cvv = validation.string(body, "cvv", min_len=3, max_len=4, strip=False)
    tokenised = tokenize_card(number, expiry, cvv)
    body.pop("number", None)
    body.pop("cvv", None)
    del number, cvv
    with db.transaction(db.SECURE) as cur:
        if repo.lock_active_cards(cur, principal.user_id) >= MAX_ACTIVE_CARDS:
            raise Conflict(f"You can save up to {MAX_ACTIVE_CARDS} active cards")
        card_id = repo.insert_card(
            cur, principal.user_id, holder_name=holder_name, expiry=expiry, **tokenised,
        )
        row = repo.get_card(cur, principal.user_id, card_id)
    return 201, row


def delete_card(event):
    principal = require_auth(event)
    card_id = validation.path_id(event, "id")
    with db.transaction(db.SECURE) as cur:
        if not repo.deactivate_card(cur, principal.user_id, card_id):
            raise NotFound("Card not found")
    return 200, {"id": card_id, "removed": True}


lambda_handler = make_handler({
    "GET /account": get_account,
    "PATCH /account": patch_account,
    "GET /account/addresses": get_addresses,
    "POST /account/addresses": post_address,
    "PATCH /account/addresses/{id}": patch_address,
    "DELETE /account/addresses/{id}": delete_address,
    "GET /account/cards": get_cards,
    "POST /account/cards": post_card,
    "DELETE /account/cards/{id}": delete_card,
})
