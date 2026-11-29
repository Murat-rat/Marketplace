"""checkout Lambda tests: auth, input, ownership, procedure errors, payment outcomes,
compensation and the per-user lock. MySQL and DynamoDB are replaced by FakeStore,
which also checks that each step runs on the right database (CORE vs SECURE)."""

import importlib.util
import json
import sys
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import pytest

from common.auth_jwt import issue_token

CHECKOUT_DIR = Path(__file__).resolve().parents[1] / "backend" / "lambdas" / "checkout"
BUYER = 7
TOTAL = Decimal("350.00")


class FakeStore:
    def __init__(self, repo):
        self.repo = repo
        self.cart = [{"user_id": BUYER, "product_id": 11, "quantity": 2},
                     {"user_id": BUYER, "product_id": 12, "quantity": 1}]
        self.cards = {(BUYER, 5): {"id": 5, "gateway_token": "tok_" + "a" * 32, "last4": "1111", "brand": "Visa"},
                      (BUYER, 6): {"id": 6, "gateway_token": "tok_" + "b" * 32, "last4": "0002", "brand": "Visa"}}
        self.place_error = None
        self.lock_free = True
        self.fail_record_approved = False
        self.fail_cancel = False
        self.calls = []

    def log(self, name, **kw):
        self.calls.append((name, kw))

    def names(self):
        return [name for name, _ in self.calls]

    def kw(self, name):
        return next(kw for n, kw in self.calls if n == name)

    # ----- fakes with the same signatures as repository.py -----
    def acquire_checkout_lock(self, cur, user_id):
        assert cur == "CORE"
        self.log("lock", user_id=user_id)
        return self.lock_free

    def release_checkout_lock(self, cur, user_id):
        assert cur == "CORE"
        self.log("unlock", user_id=user_id)

    def list_cart_items(self, user_id):
        self.log("read_cart", user_id=user_id)
        return [dict(i) for i in self.cart if i["user_id"] == user_id]

    def get_active_card(self, cur, *, user_id, card_id):
        assert cur == "SECURE"  # cards live only in RDS #2
        self.log("get_card", user_id=user_id, card_id=card_id)
        return self.cards.get((user_id, card_id))

    def place_order(self, cur, *, user_id, address_id, items):
        assert cur == "CORE"
        self.log("place_order", user_id=user_id, address_id=address_id, items=items)
        if self.place_error:
            raise self.repo.ProcedureError(self.place_error)
        return 101, TOTAL

    def record_payment(self, cur, *, order_id, card_id, amount, reference, approved):
        assert cur == "SECURE"
        self.log("record_payment", order_id=order_id, card_id=card_id, amount=amount, approved=approved)
        if approved and self.fail_record_approved:
            raise RuntimeError("db down")

    def mark_order_paid(self, cur, order_id):
        assert cur == "CORE"
        self.log("mark_paid", order_id=order_id)
        return True

    def cancel_order(self, cur, *, order_id, user_id):
        assert cur == "CORE"
        self.log("cancel_order", order_id=order_id, user_id=user_id)
        if self.fail_cancel:
            raise RuntimeError("db down")

    def mark_payment_refunded(self, cur, order_id):
        assert cur == "SECURE"
        self.log("refund", order_id=order_id)

    def clear_cart(self, user_id, items):
        self.log("clear_cart", user_id=user_id, product_ids=sorted(int(i["product_id"]) for i in items))


@pytest.fixture
def checkout(monkeypatch):
    sys.path.insert(0, str(CHECKOUT_DIR))
    sys.modules.pop("repository", None)
    spec = importlib.util.spec_from_file_location("checkout_handler", CHECKOUT_DIR / "handler.py")
    handler = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(handler)
    sys.path.remove(str(CHECKOUT_DIR))

    @contextmanager
    def transaction(prefix):
        yield prefix  # the "cursor" tells the fake which database it is on

    monkeypatch.setattr(handler.db, "transaction", transaction)
    store = FakeStore(handler.repo)
    for name in ("acquire_checkout_lock", "release_checkout_lock", "list_cart_items", "get_active_card",
                 "place_order", "record_payment", "mark_order_paid", "cancel_order",
                 "mark_payment_refunded", "clear_cart"):
        monkeypatch.setattr(handler.repo, name, getattr(store, name))
    handler.store = store
    return handler


def call(handler, body, token=True, user=BUYER):
    headers = {"authorization": "Bearer " + issue_token(user, "buyer", None)[0]} if token else {}
    event = {"routeKey": "POST /checkout", "headers": headers,
             "body": json.dumps(body) if body is not None else None}
    resp = handler.lambda_handler(event, None)
    return resp["statusCode"], json.loads(resp["body"])


OK = {"address_id": 3, "card_id": 5}


# ---------- auth and input ----------

def test_requires_login(checkout):
    assert call(checkout, OK, token=False)[0] == 401
    assert checkout.store.calls == []


@pytest.mark.parametrize("body", [
    {}, {"address_id": 3}, {"address_id": "3", "card_id": 5}, {"address_id": 3, "card_id": 0},
    {"address_id": 3, "card_id": 5, "total": "0.01"},                       # prices never come from the client
    {"address_id": 3, "card_id": 5, "items": [{"product_id": 11, "quantity": 99}]},
    {"address_id": 3, "card_id": 5, "user_id": 1},                          # identity only from the token
])
def test_rejects_bad_input(checkout, body):
    assert call(checkout, body)[0] == 400
    assert "place_order" not in checkout.store.names()


# ---------- lock ----------

def test_second_simultaneous_checkout_is_refused(checkout):
    checkout.store.lock_free = False
    status, body = call(checkout, OK)
    assert status == 409 and "in progress" in body["message"]
    assert checkout.store.names() == ["lock"]  # nothing read, nothing bought


def test_lock_is_released_even_on_errors(checkout):
    checkout.store.cart = []
    assert call(checkout, OK)[0] == 409
    assert checkout.store.names()[-1] == "unlock"


# ---------- before the order ----------

def test_empty_cart(checkout):
    checkout.store.cart = []
    status, body = call(checkout, OK)
    assert status == 409 and "empty" in body["message"]
    assert "place_order" not in checkout.store.names()


@pytest.mark.parametrize("card_id, user", [(99, BUYER), (5, 8)])  # missing card / someone else's card
def test_card_must_be_the_callers(checkout, card_id, user):
    checkout.store.cart.append({"user_id": 8, "product_id": 11, "quantity": 1})
    status, _ = call(checkout, {"address_id": 3, "card_id": card_id}, user=user)
    assert status == 404
    assert checkout.store.kw("get_card")["user_id"] == user  # looked up with the token's user
    assert "place_order" not in checkout.store.names()


@pytest.mark.parametrize("code, status", [
    ("ADDRESS_NOT_FOUND", 404), ("USER_NOT_FOUND", 404), ("INVALID_ITEMS", 400), ("INVALID_INPUT", 400),
    ("OUT_OF_STOCK", 409), ("PRODUCT_UNAVAILABLE", 409), ("OWN_PRODUCT", 409), ("TOTAL_TOO_LARGE", 409),
    ("SOMETHING_NEW", 409),
])
def test_procedure_errors_are_mapped(checkout, code, status):
    checkout.store.place_error = code
    resp_status, body = call(checkout, OK)
    assert resp_status == status and code not in body["message"]  # no internal codes leak
    assert "record_payment" not in checkout.store.names()  # nobody is charged


# ---------- payment outcomes ----------

def test_approved_payment(checkout):
    status, body = call(checkout, OK)
    assert status == 201
    assert body["order_id"] == 101 and body["status"] == "paid" and body["total"] == "350.00"
    store = checkout.store
    assert store.kw("place_order")["items"] == [{"product_id": 11, "quantity": 2},
                                                {"product_id": 12, "quantity": 1}]
    payment = store.kw("record_payment")
    assert payment["approved"] is True and payment["amount"] == TOTAL and payment["order_id"] == 101
    assert store.names()[-2:] == ["clear_cart", "unlock"]
    assert store.kw("clear_cart")["product_ids"] == [11, 12]
    assert "cancel_order" not in store.names()
    assert "gateway_token" not in json.dumps(body) and "tok_" not in json.dumps(body)


def test_declined_card_is_recorded_and_stock_released(checkout):
    status, body = call(checkout, {"address_id": 3, "card_id": 6})  # last4 0002
    assert status == 402 and body["error"] == "payment_declined"
    store = checkout.store
    assert store.kw("record_payment")["approved"] is False
    assert store.kw("cancel_order") == {"order_id": 101, "user_id": BUYER}
    assert "mark_paid" not in store.names() and "clear_cart" not in store.names()  # cart kept


def test_declined_still_reported_if_cancel_fails(checkout):
    checkout.store.fail_cancel = True
    assert call(checkout, {"address_id": 3, "card_id": 6})[0] == 402


def test_failure_after_order_cancels_and_refunds(checkout):
    checkout.store.fail_record_approved = True
    status, body = call(checkout, OK)
    assert status == 500 and "db down" not in json.dumps(body)  # generic message only
    store = checkout.store
    assert "cancel_order" in store.names() and "refund" in store.names()
    assert "clear_cart" not in store.names()
    assert store.names()[-1] == "unlock"
