"""sales Lambda tests: seller-only access, ownership, procedure error mapping and refunds.

The handler tests replace the repository with fakes; the repository tests use a
fake cursor to check the SQL is parameterised, filtered by seller, and that
stored procedure errors (MySQL 1644) become ProcedureError.
"""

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

SALES_DIR = Path(__file__).resolve().parents[1] / "backend" / "lambdas" / "sales"
SELLER_USER, SELLER_ID, OTHER_SELLER_ID = 10, 3, 4

SHIPMENT_ROW = {
    "id": 50, "status": "preparing", "carrier": None, "tracking_number": None, "shipped_at": None,
    "order_id": 900, "ordered_at": dt.datetime(2026, 11, 20, 12, 0), "order_status": "paid",
    "shipping_address": "Av. Siempre Viva 742, Cuernavaca, 62000",
}
ITEM_ROW = {"shipment_id": 50, "product_id": 7, "name": "Nova X5", "quantity": 2,
            "unit_price": Decimal("100.50"), "status": "confirmed"}


def _load(name: str):
    sys.path.insert(0, str(SALES_DIR))
    sys.modules.pop("repository", None)
    spec = importlib.util.spec_from_file_location(name, SALES_DIR / f"{name.split('_')[1]}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    sys.path.remove(str(SALES_DIR))
    return module


@pytest.fixture
def sales(monkeypatch):
    handler = _load("sales_handler")
    handler.prefixes = []
    handler.calls = []
    handler.refunds = []
    handler.order_status = "shipped"
    handler.procedure_error = None
    handler.refund_rows = 1

    @contextmanager
    def transaction(prefix):
        handler.prefixes.append(prefix)
        yield object()

    def list_shipments(cur, **kwargs):
        handler.calls.append(("list", kwargs))
        rows = [SHIPMENT_ROW] if kwargs["seller_id"] == SELLER_ID else []
        return len(rows), rows

    def list_items(cur, **kwargs):
        return [ITEM_ROW] if kwargs["seller_id"] == SELLER_ID and 50 in kwargs["shipment_ids"] else []

    def update_shipment_status(cur, **kwargs):
        handler.calls.append(("update", kwargs))
        if handler.procedure_error:
            raise handler.repo.ProcedureError(handler.procedure_error)
        return handler.order_status

    def refund_order_payment(scur, order_id):
        handler.refunds.append(order_id)
        return handler.refund_rows

    monkeypatch.setattr(handler.db, "transaction", transaction)
    monkeypatch.setattr(handler.repo, "list_shipments", list_shipments)
    monkeypatch.setattr(handler.repo, "list_items", list_items)
    monkeypatch.setattr(handler.repo, "update_shipment_status", update_shipment_status)
    monkeypatch.setattr(handler.repo, "get_order_id", lambda cur, **kw: 900)
    monkeypatch.setattr(handler.repo, "refund_order_payment", refund_order_payment)
    return handler


def _token(seller_id=SELLER_ID, user_id=SELLER_USER):
    return issue_token(user_id, "buyer", seller_id)[0]


def call(handler, route, *, query=None, path=None, body=None, token="seller"):
    headers = {}
    if token == "seller":
        headers["authorization"] = "Bearer " + _token()
    elif token == "buyer":
        headers["authorization"] = "Bearer " + _token(seller_id=None, user_id=20)
    elif token:
        headers["authorization"] = "Bearer " + token
    event = {
        "routeKey": route, "headers": headers, "queryStringParameters": query, "pathParameters": path,
        "body": json.dumps(body) if body is not None else None,
    }
    resp = handler.lambda_handler(event, None)
    return resp["statusCode"], json.loads(resp["body"])


def ship(handler, body, shipment_id="50", **kwargs):
    return call(handler, "POST /sales/shipments/{id}/status", path={"id": shipment_id}, body=body, **kwargs)


SHIPPED = {"status": "shipped", "carrier": "DHL", "tracking": "1Z999"}


# ---------- auth ----------

@pytest.mark.parametrize("route", ["GET /sales", "POST /sales/shipments/{id}/status"])
def test_requires_login(sales, route):
    assert call(sales, route, path={"id": "50"}, body=SHIPPED, token=None)[0] == 401
    assert call(sales, route, path={"id": "50"}, body=SHIPPED, token="not-a-jwt")[0] == 401
    assert sales.calls == []


@pytest.mark.parametrize("route", ["GET /sales", "POST /sales/shipments/{id}/status"])
def test_buyers_are_forbidden(sales, route):
    assert call(sales, route, path={"id": "50"}, body=SHIPPED, token="buyer")[0] == 403
    assert sales.calls == []


# ---------- GET /sales ----------

def test_list_shape_and_totals(sales):
    status, body = call(sales, "GET /sales")
    assert status == 200
    shipment = body["shipments"][0]
    assert shipment["id"] == 50 and shipment["shipping_address"].startswith("Av. Siempre Viva")
    assert shipment["items"][0]["line_total"] == "201.00"
    assert shipment["total"] == "201.00"
    assert body["page"] == 1 and body["pages"] == 1


def test_list_uses_seller_from_token_only(sales):
    call(sales, "GET /sales")
    assert sales.calls[0][1]["seller_id"] == SELLER_ID
    assert sales.prefixes == ["CORE"]  # listing never touches RDS #2


def test_list_never_exposes_buyer_identity(sales):
    _, body = call(sales, "GET /sales")
    text = json.dumps(body)
    for leak in ("user_id", "email", "phone", "buyer"):
        assert leak not in text


def test_other_seller_sees_nothing(sales):
    token = _token(seller_id=OTHER_SELLER_ID, user_id=11)
    status, body = call(sales, "GET /sales", token=token)
    assert status == 200 and body["shipments"] == [] and body["total"] == 0


def test_status_filter_and_pagination(sales):
    call(sales, "GET /sales", query={"status": "shipped", "page": "3"})
    kwargs = sales.calls[0][1]
    assert kwargs["status"] == "shipped" and kwargs["offset"] == 40 and kwargs["limit"] == 20


@pytest.mark.parametrize("query", [
    {"status": "paid"},
    {"status": "shipped' OR 1=1"},
    {"page": "0"},
    {"page": "abc"},
    {"seller_id": "4"},
])
def test_list_rejects_bad_parameters(sales, query):
    assert call(sales, "GET /sales", query=query)[0] == 400
    assert sales.calls == []


# ---------- POST /sales/shipments/{id}/status ----------

def test_ship_passes_validated_values(sales):
    status, body = ship(sales, {"status": "shipped", "carrier": "  DHL ", "tracking": "1Z999"})
    assert status == 200 and body["order_status"] == "shipped" and body["refunded"] is False
    kwargs = sales.calls[0][1]
    assert kwargs == {"seller_id": SELLER_ID, "shipment_id": 50, "status": "shipped",
                      "carrier": "DHL", "tracking": "1Z999"}
    assert sales.refunds == []


@pytest.mark.parametrize("body", [
    {},
    {"status": "preparing"},
    {"status": "cancelled"},
    {"status": "shipped"},                                  # carrier and tracking missing
    {"status": "shipped", "carrier": "DHL"},
    {"status": "shipped", "carrier": "x" * 51, "tracking": "1"},
    {"status": "shipped", "carrier": "DHL", "tracking": "1" * 31},
    {"status": "delivered", "carrier": "DHL"},              # carrier only when shipping
    {"status": "delivered", "seller_id": OTHER_SELLER_ID},  # unknown field
    {"status": 1},
])
def test_update_rejects_bad_input(sales, body):
    assert ship(sales, body)[0] == 400
    assert sales.calls == []


@pytest.mark.parametrize("shipment_id", ["abc", "-1", "1 OR 1=1", ""])
def test_update_rejects_bad_id(sales, shipment_id):
    assert ship(sales, SHIPPED, shipment_id=shipment_id)[0] == 400


@pytest.mark.parametrize("code, expected", [
    ("SHIPMENT_NOT_FOUND", 404),
    ("ORDER_NOT_PAID", 409),
    ("INVALID_TRANSITION", 409),
    ("INVALID_STATUS", 400),
    ("CARRIER_REQUIRED", 400),
    ("SELLER_INACTIVE", 403),
    ("SOMETHING_NEW", 409),
])
def test_procedure_errors_are_mapped(sales, code, expected):
    sales.procedure_error = code
    status, body = ship(sales, {"status": "delivered"})
    assert status == expected
    assert code not in json.dumps(body)  # internal codes are not shown
    assert sales.refunds == []


def test_other_sellers_shipment_is_not_found(sales):
    # The procedure answers SHIPMENT_NOT_FOUND for another seller's shipment.
    sales.procedure_error = "SHIPMENT_NOT_FOUND"
    assert ship(sales, {"status": "delivered"}, token=_token(seller_id=OTHER_SELLER_ID, user_id=11))[0] == 404
    assert sales.calls[0][1]["seller_id"] == OTHER_SELLER_ID


def test_refund_only_when_order_becomes_cancelled(sales):
    sales.order_status = "cancelled"
    status, body = ship(sales, {"status": "returned"})
    assert status == 200 and body["refunded"] is True
    assert sales.refunds == [900]
    assert sales.prefixes == ["CORE", "SECURE"]


@pytest.mark.parametrize("order_status", ["shipped", "delivered", "paid"])
def test_no_refund_for_other_outcomes(sales, order_status):
    sales.order_status = order_status
    ship(sales, {"status": "returned"})
    assert sales.refunds == []
    assert "SECURE" not in sales.prefixes


def test_cancelled_without_approved_payment(sales):
    sales.order_status = "cancelled"
    sales.refund_rows = 0
    assert ship(sales, {"status": "returned"})[1]["refunded"] is False


def test_refund_failure_keeps_shipment_update(sales, monkeypatch):
    sales.order_status = "cancelled"

    def broken(scur, order_id):
        raise RuntimeError("RDS #2 unreachable")

    monkeypatch.setattr(sales.repo, "refund_order_payment", broken)
    status, body = ship(sales, {"status": "returned"})
    assert status == 200 and body["refunded"] is False


# ---------- repository ----------

class FakeCursor:
    def __init__(self, results=None, error=None):
        self.executed = []
        self.results = list(results or [])
        self.error = error
        self.rowcount = 1

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        if self.error is not None:
            raise self.error

    def fetchone(self):
        return self.results.pop(0)

    def fetchall(self):
        return self.results.pop(0)


@pytest.fixture
def repo():
    return _load("sales_repository")


def test_repo_list_filters_by_seller_with_placeholders(repo):
    cur = FakeCursor(results=[{"total": 1}, [SHIPMENT_ROW]])
    total, rows = repo.list_shipments(cur, seller_id=SELLER_ID, status="shipped", limit=20, offset=0)
    assert total == 1 and rows == [SHIPMENT_ROW]
    count_sql, count_params = cur.executed[0]
    assert count_params == (SELLER_ID, SELLER_ID, "shipped")
    assert "o.status <> 'pending'" in count_sql
    assert cur.executed[1][1] == (SELLER_ID, SELLER_ID, "shipped", 20, 0)


def test_repo_items_use_one_placeholder_per_id(repo):
    cur = FakeCursor(results=[[ITEM_ROW]])
    repo.list_items(cur, seller_id=SELLER_ID, shipment_ids=[50, 51])
    sql, params = cur.executed[0]
    assert "IN (%s, %s)" in sql and params == (SELLER_ID, 50, 51)
    assert repo.list_items(FakeCursor(), seller_id=SELLER_ID, shipment_ids=[]) == []


def test_repo_procedure_signal_becomes_procedure_error(repo):
    cur = FakeCursor(error=pymysql.err.OperationalError(1644, "INVALID_TRANSITION"))
    with pytest.raises(repo.ProcedureError) as info:
        repo.update_shipment_status(cur, seller_id=SELLER_ID, shipment_id=50, status="delivered",
                                    carrier=None, tracking=None)
    assert info.value.code == "INVALID_TRANSITION"


def test_repo_other_mysql_errors_propagate(repo):
    cur = FakeCursor(error=pymysql.err.OperationalError(2013, "Lost connection"))
    with pytest.raises(pymysql.err.OperationalError):
        repo.update_shipment_status(cur, seller_id=SELLER_ID, shipment_id=50, status="delivered",
                                    carrier=None, tracking=None)


def test_repo_procedure_call_and_result(repo):
    cur = FakeCursor(results=[{"order_status": "shipped"}])
    result = repo.update_shipment_status(cur, seller_id=SELLER_ID, shipment_id=50, status="shipped",
                                         carrier="DHL", tracking="1Z")
    assert result == "shipped"
    sql, params = cur.executed[0]
    assert sql.startswith("CALL sp_update_shipment_status(") and params == (SELLER_ID, 50, "shipped", "DHL", "1Z")


def test_repo_refund_only_touches_approved_payment(repo):
    cur = FakeCursor()
    assert repo.refund_order_payment(cur, 900) == 1
    sql, params = cur.executed[0]
    assert "status = 'approved'" in sql and params == (900,)
