"""My orders Lambda tests: ownership, pagination, detail and safe cancellation."""

import datetime as dt
import importlib.util
import json
import sys
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import pymysql
import pytest

from common.auth_jwt import issue_token


ORDERS_DIR = Path(__file__).resolve().parents[1] / "backend" / "lambdas" / "orders"
USER_ID = 12
ORDER_ID = 90
ORDER = {
    "id": ORDER_ID,
    "created_at": dt.datetime(2026, 11, 29, 16, 30),
    "total": Decimal("1299.50"),
    "status": "paid",
    "shipping_address": "Main Street 10, Puebla, 72000",
}
ITEM = {
    "product_id": 4, "name": "Wireless Headphones", "quantity": 2,
    "unit_price": Decimal("649.75"), "status": "confirmed",
    "image": "https://example.com/headphones.jpg",
}
SHIPMENT = {
    "id": 70, "status": "preparing", "carrier": None, "tracking_number": None,
}


def _load(name: str):
    sys.path.insert(0, str(ORDERS_DIR))
    sys.modules.pop("repository", None)
    spec = importlib.util.spec_from_file_location(name, ORDERS_DIR / f"{name.split('_')[1]}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    sys.path.remove(str(ORDERS_DIR))
    return module


@pytest.fixture
def orders(monkeypatch):
    handler = _load("orders_handler")
    handler.calls = []
    handler.prefixes = []
    handler.order = dict(ORDER)
    handler.was_paid = True
    handler.procedure_error = None
    handler.refund_rows = 1
    handler.refund_error = False

    @contextmanager
    def transaction(prefix):
        handler.prefixes.append(prefix)
        yield object()

    def list_orders(cur, **kwargs):
        handler.calls.append(("list", kwargs))
        return 1, [{key: ORDER[key] for key in ("id", "created_at", "total", "status")} |
                   {"item_count": 1}]

    def get_order(cur, **kwargs):
        handler.calls.append(("get", kwargs))
        return dict(handler.order) if kwargs["user_id"] == USER_ID else None

    def list_order_items(cur, **kwargs):
        handler.calls.append(("items", kwargs))
        return [dict(ITEM)]

    def list_shipments(cur, **kwargs):
        handler.calls.append(("shipments", kwargs))
        return [dict(SHIPMENT)]

    def payment_status(cur, order_id):
        handler.calls.append(("payment", {"order_id": order_id}))
        return "approved"

    def cancel(cur, **kwargs):
        handler.calls.append(("cancel", kwargs))
        if handler.procedure_error:
            raise handler.repo.ProcedureError(handler.procedure_error)
        return handler.was_paid

    def refund(cur, order_id):
        handler.calls.append(("refund", {"order_id": order_id}))
        if handler.refund_error:
            raise RuntimeError("secure database unavailable")
        return handler.refund_rows

    monkeypatch.setattr(handler.db, "transaction", transaction)
    monkeypatch.setattr(handler.repo, "list_orders", list_orders)
    monkeypatch.setattr(handler.repo, "get_order", get_order)
    monkeypatch.setattr(handler.repo, "list_order_items", list_order_items)
    monkeypatch.setattr(handler.repo, "list_shipments", list_shipments)
    monkeypatch.setattr(handler.repo, "get_payment_status", payment_status)
    monkeypatch.setattr(handler.repo, "cancel_order", cancel)
    monkeypatch.setattr(handler.repo, "refund_payment", refund)
    return handler


def _token(user_id=USER_ID):
    return issue_token(user_id, "buyer", None)[0]


def call(handler, route, *, query=None, path=None, body=None, token=True):
    headers = {"authorization": "Bearer " + _token()} if token is True else {}
    if isinstance(token, str):
        headers = {"authorization": "Bearer " + token}
    event = {
        "routeKey": route,
        "headers": headers,
        "queryStringParameters": query,
        "pathParameters": path,
        "body": json.dumps(body) if body is not None else None,
    }
    response = handler.lambda_handler(event, None)
    return response["statusCode"], json.loads(response["body"])


def detail(handler, order_id=str(ORDER_ID), **kwargs):
    return call(handler, "GET /orders/{id}", path={"id": order_id}, **kwargs)


def cancel(handler, order_id=str(ORDER_ID), body=None, **kwargs):
    return call(handler, "POST /orders/{id}/cancel", path={"id": order_id}, body=body, **kwargs)


@pytest.mark.parametrize("route", ["GET /orders", "GET /orders/{id}", "POST /orders/{id}/cancel"])
def test_every_route_requires_login(orders, route):
    status, _ = call(orders, route, path={"id": str(ORDER_ID)}, token=False)
    assert status == 401
    assert orders.calls == []


def test_list_is_paginated_and_uses_jwt_user(orders):
    status, body = call(orders, "GET /orders", query={"page": "3"})
    assert status == 200
    assert body["orders"][0]["item_count"] == 1
    assert body["page"] == 3 and body["page_size"] == 20
    assert orders.calls == [("list", {"user_id": USER_ID, "limit": 20, "offset": 40})]
    assert orders.prefixes == ["CORE"]


@pytest.mark.parametrize("query", [
    {"page": "0"}, {"page": "abc"}, {"page": "1001"}, {"user_id": "1"},
])
def test_list_rejects_invalid_or_unknown_parameters(orders, query):
    assert call(orders, "GET /orders", query=query)[0] == 400
    assert orders.calls == []


def test_detail_has_only_safe_owned_data(orders):
    status, body = detail(orders)
    assert status == 200
    assert body["id"] == ORDER_ID and body["payment_status"] == "approved"
    assert body["items"][0] == {
        "product_id": 4, "name": "Wireless Headphones", "quantity": 2,
        "unit_price": "649.75", "status": "confirmed",
        "image_url": "https://example.com/headphones.jpg",
    }
    assert body["shipments"] == [SHIPMENT]
    serialized = json.dumps(body)
    for secret in ("gateway_reference", "gateway_token", "card_id", "user_id"):
        assert secret not in serialized
    assert orders.prefixes == ["CORE", "SECURE"]


def test_foreign_order_is_not_found_before_sensitive_database(orders, monkeypatch):
    monkeypatch.setattr(orders.repo, "get_order", lambda cur, **kwargs: None)
    status, body = detail(orders)
    assert status == 404 and body["error"] == "not_found"
    assert orders.prefixes == ["CORE"]
    assert not any(name == "payment" for name, _ in orders.calls)


@pytest.mark.parametrize("value", ["abc", "-1", "0", "1 OR 1=1", ""])
def test_detail_and_cancel_reject_bad_ids(orders, value):
    assert detail(orders, value)[0] == 400
    assert cancel(orders, value)[0] == 400


def test_detail_rejects_unknown_query_parameter(orders):
    assert detail(orders, query={"user_id": "1"})[0] == 400


def test_paid_cancel_refunds_only_after_procedure(orders):
    status, body = cancel(orders)
    assert status == 200 and body == {"order_id": ORDER_ID, "status": "cancelled", "refunded": True}
    assert [name for name, _ in orders.calls] == ["cancel", "refund"]
    assert orders.calls[0][1] == {"user_id": USER_ID, "order_id": ORDER_ID}
    assert orders.prefixes == ["CORE", "SECURE"]


def test_unpaid_cancel_never_touches_sensitive_database(orders):
    orders.was_paid = False
    status, body = cancel(orders)
    assert status == 200 and body["refunded"] is False
    assert [name for name, _ in orders.calls] == ["cancel"]
    assert orders.prefixes == ["CORE"]


@pytest.mark.parametrize("code, expected", [
    ("ORDER_NOT_FOUND", 404),
    ("ORDER_NOT_CANCELLABLE", 409),
    ("SOMETHING_NEW", 409),
])
def test_cancel_maps_procedure_errors(orders, code, expected):
    orders.procedure_error = code
    status, _ = cancel(orders)
    assert status == expected
    assert [name for name, _ in orders.calls] == ["cancel"]


def test_cancel_rejects_unknown_body_fields(orders):
    assert cancel(orders, body={"user_id": 1})[0] == 400
    assert orders.calls == []


def test_refund_failure_does_not_hide_committed_cancellation(orders):
    orders.refund_error = True
    status, body = cancel(orders)
    assert status == 200 and body["status"] == "cancelled" and body["refunded"] is False


# ---------- repository SQL ----------

class FakeCursor:
    def __init__(self, one=None, all_rows=None, rowcount=1, fail=None):
        self.one = one or {}
        self.all_rows = all_rows or []
        self.rowcount = rowcount
        self.fail = fail
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append((" ".join(sql.split()), params))
        if self.fail and len(self.calls) == 1:
            raise self.fail

    def fetchone(self):
        return self.one

    def fetchall(self):
        return self.all_rows


def test_repository_list_filters_user_and_orders_newest():
    repo = _load("orders_repository")
    cur = FakeCursor(one={"total": 2}, all_rows=[{"id": 2}])
    total, rows = repo.list_orders(cur, user_id=USER_ID, limit=20, offset=0)
    assert total == 2 and rows == [{"id": 2}]
    assert cur.calls[0][1] == (USER_ID,)
    sql, params = cur.calls[1]
    assert "WHERE o.user_id = %s" in sql
    assert "ORDER BY o.created_at DESC, o.id DESC" in sql
    assert params == (USER_ID, 20, 0)


def test_repository_detail_relations_filter_the_owner():
    repo = _load("orders_repository")
    cur = FakeCursor(all_rows=[])
    repo.list_order_items(cur, user_id=USER_ID, order_id=ORDER_ID)
    repo.list_shipments(cur, user_id=USER_ID, order_id=ORDER_ID)
    for sql, params in cur.calls:
        assert "o.user_id = %s" in sql
        assert params == (ORDER_ID, USER_ID)


def test_repository_cancel_calls_procedure_with_owned_user():
    repo = _load("orders_repository")
    cur = FakeCursor(one={"was_paid": 1})
    assert repo.cancel_order(cur, user_id=USER_ID, order_id=ORDER_ID) is True
    assert cur.calls[0] == ("CALL sp_cancel_order(%s, %s, @was_paid)", (ORDER_ID, USER_ID))


def test_repository_maps_mysql_signal_and_parameterises_refund():
    repo = _load("orders_repository")
    error = pymysql.err.OperationalError(1644, "ORDER_NOT_FOUND")
    with pytest.raises(repo.ProcedureError, match="ORDER_NOT_FOUND"):
        repo.cancel_order(FakeCursor(fail=error), user_id=USER_ID, order_id=ORDER_ID)
    cur = FakeCursor(rowcount=1)
    assert repo.refund_payment(cur, ORDER_ID) == 1
    sql, params = cur.calls[0]
    assert "status = 'approved'" in sql and params == (ORDER_ID,)
