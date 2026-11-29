"""Account Lambda tests with in-memory substitutes for both databases."""

import importlib.util
import json
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from common.auth_jwt import issue_token

ACCOUNT_DIR = Path(__file__).resolve().parents[1] / "backend" / "lambdas" / "account"


@pytest.fixture
def account(monkeypatch):
    sys.path.insert(0, str(ACCOUNT_DIR))
    sys.modules.pop("repository", None)
    spec = importlib.util.spec_from_file_location("account_handler", ACCOUNT_DIR / "handler.py")
    handler = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(handler)
    sys.path.remove(str(ACCOUNT_DIR))

    data = {
        "profiles": {
            1: {"name": "Ana", "email": "ana@test.com", "phone": None, "store_name": None},
            2: {"name": "Ben", "email": "ben@test.com", "phone": "5512345678", "store_name": "Ben Store"},
        },
        "addresses": [],
        "cards": [],
        "card_inserts": [],
    }

    @contextmanager
    def transaction(prefix):
        yield prefix

    monkeypatch.setattr(handler.db, "transaction", transaction)
    repo = handler.repo

    monkeypatch.setattr(repo, "get_profile", lambda cur, uid: dict(data["profiles"][uid]) if uid in data["profiles"] else None)

    def update_profile(cur, uid, **changes):
        data["profiles"][uid].update(changes)
    monkeypatch.setattr(repo, "update_profile", update_profile)

    def own_addresses(uid):
        return [row for row in data["addresses"] if row["user_id"] == uid]

    monkeypatch.setattr(repo, "list_addresses", lambda cur, uid: [public_address(row) for row in own_addresses(uid)])
    monkeypatch.setattr(repo, "get_address", lambda cur, uid, aid: next(
        (public_address(row) for row in data["addresses"] if row["id"] == aid and row["user_id"] == uid), None))
    monkeypatch.setattr(repo, "lock_addresses", lambda cur, uid: len(own_addresses(uid)))

    def clear_defaults(cur, uid):
        for row in own_addresses(uid):
            row["is_default"] = False
    monkeypatch.setattr(repo, "clear_default_addresses", clear_defaults)

    def insert_address(cur, uid, **values):
        aid = max((row["id"] for row in data["addresses"]), default=0) + 1
        data["addresses"].append({"id": aid, "user_id": uid, **values})
        return aid
    monkeypatch.setattr(repo, "insert_address", insert_address)

    def update_address(cur, uid, aid, changes):
        row = next(row for row in data["addresses"] if row["id"] == aid and row["user_id"] == uid)
        row.update(changes)
    monkeypatch.setattr(repo, "update_address", update_address)

    def delete_address(cur, uid, aid):
        row = next((row for row in data["addresses"] if row["id"] == aid and row["user_id"] == uid), None)
        if row is None:
            return False
        data["addresses"].remove(row)
        return True
    monkeypatch.setattr(repo, "delete_address", delete_address)

    def own_cards(uid):
        return [row for row in data["cards"] if row["user_id"] == uid and row["is_active"]]

    monkeypatch.setattr(repo, "list_cards", lambda cur, uid: [public_card(row) for row in own_cards(uid)])
    monkeypatch.setattr(repo, "lock_active_cards", lambda cur, uid: len(own_cards(uid)))

    def insert_card(cur, uid, **values):
        data["card_inserts"].append(repr(values))
        cid = max((row["id"] for row in data["cards"]), default=0) + 1
        data["cards"].append({"id": cid, "user_id": uid, "is_active": True, **values})
        return cid
    monkeypatch.setattr(repo, "insert_card", insert_card)
    monkeypatch.setattr(repo, "get_card", lambda cur, uid, cid: next(
        (public_card(row) for row in own_cards(uid) if row["id"] == cid), None))

    def deactivate_card(cur, uid, cid):
        row = next((row for row in own_cards(uid) if row["id"] == cid), None)
        if row is None:
            return False
        row["is_active"] = False
        return True
    monkeypatch.setattr(repo, "deactivate_card", deactivate_card)

    handler.data = data
    return handler


def public_address(row):
    return {key: row[key] for key in ("id", "label", "address_line", "city", "postal_code", "is_default")}


def public_card(row):
    return {key: row[key] for key in ("id", "holder_name", "brand", "last4", "expiry")}


def call(handler, route, body=None, *, user_id=1, authenticated=True, path=None):
    headers = {}
    if authenticated:
        token, _ = issue_token(user_id, "buyer", None)
        headers["Authorization"] = f"Bearer {token}"
    event = {"routeKey": route, "headers": headers, "pathParameters": path or {}}
    if body is not None:
        event["body"] = json.dumps(body)
    response = handler.lambda_handler(event, None)
    return response["statusCode"], json.loads(response["body"])


ROUTES = [
    ("GET /account", None, None),
    ("PATCH /account", {"name": "New Name"}, None),
    ("GET /account/addresses", None, None),
    ("POST /account/addresses", {"address_line": "1 Main St", "city": "City", "postal_code": "12345"}, None),
    ("PATCH /account/addresses/{id}", {"city": "Other"}, {"id": "1"}),
    ("DELETE /account/addresses/{id}", None, {"id": "1"}),
    ("GET /account/cards", None, None),
    ("POST /account/cards", {"holder_name": "Ana Test", "number": "4111111111111111", "expiry": "12/99", "cvv": "123"}, None),
    ("DELETE /account/cards/{id}", None, {"id": "1"}),
]


@pytest.mark.parametrize("route, body, path", ROUTES)
def test_every_route_requires_login(account, route, body, path):
    assert call(account, route, body, authenticated=False, path=path)[0] == 401


def test_profile_is_private_and_only_name_phone_can_change(account):
    status, body = call(account, "GET /account", user_id=2)
    assert status == 200 and body["seller"] == {"store_name": "Ben Store"}
    status, body = call(account, "PATCH /account", {"name": "Ana Maria", "phone": "+525512345678"})
    assert status == 200 and body["name"] == "Ana Maria" and body["email"] == "ana@test.com"
    assert call(account, "PATCH /account", {})[0] == 400
    assert call(account, "PATCH /account", {"email": "other@test.com"})[0] == 400
    assert call(account, "PATCH /account", {"phone": None})[1]["phone"] is None


def address_body(**changes):
    return {"label": "Home", "address_line": "1 Main St", "city": "Mexico City",
            "postal_code": "01000", "is_default": False, **changes}


def test_address_crud_and_default_is_exclusive(account):
    first = call(account, "POST /account/addresses", address_body(is_default=True))[1]
    second = call(account, "POST /account/addresses", address_body(label="Office", is_default=True))[1]
    status, listed = call(account, "GET /account/addresses")
    assert status == 200 and len(listed["addresses"]) == 2
    assert next(row for row in listed["addresses"] if row["id"] == first["id"])["is_default"] is False
    assert next(row for row in listed["addresses"] if row["id"] == second["id"])["is_default"] is True
    changed = call(account, "PATCH /account/addresses/{id}", {"city": "Puebla"}, path={"id": str(first["id"])})
    assert changed[1]["city"] == "Puebla"
    assert call(account, "DELETE /account/addresses/{id}", path={"id": str(first["id"])})[0] == 200


def test_addresses_enforce_ownership_validation_and_limit(account):
    foreign = call(account, "POST /account/addresses", address_body(), user_id=2)[1]
    assert call(account, "PATCH /account/addresses/{id}", {"city": "Mine"}, path={"id": str(foreign["id"])})[0] == 404
    assert call(account, "DELETE /account/addresses/{id}", path={"id": str(foreign["id"])})[0] == 404
    assert call(account, "POST /account/addresses", {**address_body(), "user_id": 2})[0] == 400
    assert call(account, "PATCH /account/addresses/{id}", {}, path={"id": "1"})[0] == 400
    for index in range(10):
        assert call(account, "POST /account/addresses", address_body(label=str(index)))[0] == 201
    assert call(account, "POST /account/addresses", address_body())[0] == 409


def card_body(**changes):
    return {"holder_name": "Ana Test", "number": "4111111111111111",
            "expiry": "12/99", "cvv": "123", **changes}


def test_card_is_tokenised_and_only_safe_fields_are_returned(account):
    status, card = call(account, "POST /account/cards", card_body())
    assert status == 201 and card["last4"] == "1111" and card["brand"] == "Visa"
    assert "gateway_token" not in card and "number" not in card and "cvv" not in card
    inserted = account.data["card_inserts"][0]
    assert "4111111111111111" not in inserted and "'cvv'" not in inserted
    listed = call(account, "GET /account/cards")[1]["cards"]
    assert listed == [card]


def test_card_route_normalizes_formatted_number_and_backslash_expiry(account):
    status, card = call(account, "POST /account/cards", card_body(
        number="4111 1111 1111 1111", expiry="12\\99",
    ))
    assert status == 201
    assert card["last4"] == "1111" and card["expiry"] == "12/99"


@pytest.mark.parametrize("changes", [
    {"number": "4111111111111112"},
    {"expiry": "01/00"},
    {"cvv": "12x"},
    {"user_id": 2},
])
def test_bad_card_input_is_rejected(account, changes):
    assert call(account, "POST /account/cards", card_body(**changes))[0] == 400


def test_cards_enforce_ownership_limit_and_soft_delete(account):
    foreign = call(account, "POST /account/cards", card_body(), user_id=2)[1]
    assert call(account, "DELETE /account/cards/{id}", path={"id": str(foreign["id"])})[0] == 404
    cards = [call(account, "POST /account/cards", card_body())[1] for _ in range(5)]
    assert call(account, "POST /account/cards", card_body())[0] == 409
    assert call(account, "DELETE /account/cards/{id}", path={"id": str(cards[0]["id"])})[0] == 200
    assert account.data["cards"][1]["is_active"] is False
    assert call(account, "POST /account/cards", card_body())[0] == 201
