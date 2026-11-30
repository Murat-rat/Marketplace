"""Desktop My orders tests: API paths, UI states and the local checkout flow."""

import os
import sys
from pathlib import Path

import pytest


DESKTOP = Path(__file__).resolve().parents[1] / "desktop"
sys.path.insert(0, str(DESKTOP))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from api_client import ApiClient, ApiError  # noqa: E402
from local_demo_api import LocalDemoApi  # noqa: E402
from session import Session  # noqa: E402


USER = {"id": 1, "name": "Ana", "email": "ana@test.com", "role": "buyer", "seller_id": None}


class Response:
    def __init__(self, body):
        self.status_code = 200
        self.ok = True
        self._body = body

    def json(self):
        return self._body


def test_api_client_uses_orders_routes(monkeypatch):
    import requests

    sent = []

    def request(self, method, url, json=None, headers=None, timeout=None, params=None):
        sent.append((method, url, json, params))
        return Response({})

    monkeypatch.setattr(requests.Session, "request", request)
    session = Session()
    session.start("token", 3600, USER)
    api = ApiClient("https://api.example.com", session)

    api.get_orders(page=3)
    api.get_order(41)
    api.cancel_order(41)

    assert sent == [
        ("GET", "https://api.example.com/orders", None, {"page": 3}),
        ("GET", "https://api.example.com/orders/41", None, None),
        ("POST", "https://api.example.com/orders/41/cancel", {}, None),
    ]


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    return app


class Images:
    def load(self, url, size, callback):
        return None


ORDER = {
    "id": 41,
    "created_at": "2026-11-29T12:30:00",
    "total": "249.50",
    "status": "paid",
    "item_count": 1,
}

DETAIL = {
    **ORDER,
    "shipping_address": "<b>Main Street 1</b>, Puebla, 72000",
    "payment_status": "approved",
    "items": [{
        "product_id": 7,
        "name": "<img src=x> Headphones",
        "quantity": 1,
        "unit_price": "249.50",
        "status": "confirmed",
        "image_url": None,
    }],
    "shipments": [{
        "id": 9,
        "status": "preparing",
        "carrier": "<script>Carrier</script>",
        "tracking_number": "TRACK-1",
    }],
}


class OrdersApi:
    def __init__(self):
        self.list_error = None
        self.detail_error = None
        self.orders = [dict(ORDER)]
        self.cancelled = []
        self.pages_requested = []

    def get_orders(self, *, page=1):
        if self.list_error:
            raise self.list_error
        self.pages_requested.append(page)
        return {"orders": list(self.orders), "page": page, "page_size": 20,
                "total": 21, "pages": 2}

    def get_order(self, order_id):
        if self.detail_error:
            raise self.detail_error
        return {**DETAIL, "id": order_id}

    def cancel_order(self, order_id):
        self.cancelled.append(order_id)
        return {"order_id": order_id, "status": "cancelled", "refunded": True}


@pytest.fixture
def synchronous_orders(monkeypatch):
    import ui.views.orders_page as module

    def run(fn, success, failure):
        try:
            success(fn())
        except ApiError as err:
            failure(err)

    monkeypatch.setattr(module, "run_in_background", run)
    return module


def test_orders_list_pagination_detail_and_plain_text(qapp, synchronous_orders):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel

    api = OrdersApi()
    page = synchronous_orders.OrdersPage(api, Images())
    page.load()
    assert page.page_label.text() == "Page 1 of 2"
    assert page.next.isEnabled()
    page.next.click()
    assert api.pages_requested == [1, 2]

    page.open_order(41)
    labels = page.detail_view.findChildren(QLabel)
    texts = [label.text() for label in labels]
    assert any("<b>Main Street 1</b>" in text for text in texts)
    assert any("<img src=x> Headphones" in text for text in texts)
    assert any("<script>Carrier</script>" in text for text in texts)
    for label in labels:
        if any(marker in label.text() for marker in ("<b>", "<img", "<script>")):
            assert label.textFormat() == Qt.TextFormat.PlainText
    assert page.cancel_button.text() == "Cancel order"


def test_orders_empty_error_retry_and_session_expiry(qapp, synchronous_orders):
    api = OrdersApi()
    api.orders = []
    page = synchronous_orders.OrdersPage(api, Images())
    page.load()
    assert page.empty.isVisibleTo(page)

    api.list_error = ApiError(503, "error", "Orders are temporarily unavailable")
    page.load()
    assert "temporarily unavailable" in page.list_status.text()
    assert page.list_retry.isVisibleTo(page)

    expired = []
    page.session_expired.connect(lambda: expired.append(True))
    api.list_error = ApiError(401, "unauthorized", "Session expired")
    page.load()
    assert expired == [True]


@pytest.mark.parametrize("status, shipment_status, visible", [
    ("paid", "preparing", True),
    ("pending", "preparing", True),
    ("shipped", "preparing", False),
    ("paid", "shipped", False),
])
def test_cancel_visibility_follows_order_and_shipment_status(
        qapp, synchronous_orders, status, shipment_status, visible):
    api = OrdersApi()
    page = synchronous_orders.OrdersPage(api, Images())
    detail = {**DETAIL, "status": status,
              "shipments": [{**DETAIL["shipments"][0], "status": shipment_status}]}
    api.get_order = lambda order_id: {**detail, "id": order_id}
    page.open_order(41)
    buttons = [button.text() for button in page.detail_view.findChildren(
        synchronous_orders.QPushButton)]
    assert ("Cancel order" in buttons) is visible


def test_cancel_confirms_and_blocks_control_while_request_runs(
        qapp, monkeypatch, synchronous_orders):
    from PySide6.QtWidgets import QMessageBox

    api = OrdersApi()
    page = synchronous_orders.OrdersPage(api, Images())
    page.open_order(41)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)

    pending = {}

    def hold(fn, success, failure):
        pending.update(fn=fn, success=success, failure=failure)

    monkeypatch.setattr(synchronous_orders, "run_in_background", hold)
    page._confirm_cancel()
    assert page._busy and not page.cancel_button.isEnabled()
    result = pending["fn"]()
    assert api.cancelled == [41]

    # Let the subsequent detail reload finish synchronously.
    monkeypatch.setattr(synchronous_orders, "run_in_background", lambda fn, ok, bad: ok(fn()))
    pending["success"](result)
    assert not page._busy
    assert "refunded" in page.detail_status.text().lower()


def test_orders_button_is_available_to_every_authenticated_role(qapp):
    from ui.views.shell_view import ShellView

    shell = ShellView(OrdersApi())
    assert shell.orders_button.text() == "My orders"
    assert not shell.orders_button.isHidden()


def test_local_demo_checkout_order_and_cancel_restore_stock(monkeypatch):
    import local_demo_api as module

    product = next(row for row in module._PRODUCTS if row["id"] == 1)
    monkeypatch.setitem(product, "stock", 12)
    session = Session()
    api = LocalDemoApi(session)
    api.login("buyer@example.com", "anything")
    address = api.add_address(
        label="Home", address_line="Main Street 1", city="Puebla",
        postal_code="72000", is_default=True,
    )
    card = api.add_card(holder_name="Demo Buyer", number="4111111111111111",
                        expiry="12/99", cvv="123")
    api.add_to_cart(1)
    before = product["stock"]
    result = api.checkout(address["id"], card["id"])
    assert product["stock"] == before - 1

    listing = api.get_orders()
    assert listing["orders"][0]["id"] == result["order_id"]
    detail = api.get_order(result["order_id"])
    assert detail["status"] == "paid" and detail["payment_status"] == "approved"

    cancelled = api.cancel_order(result["order_id"])
    assert cancelled["refunded"] is True
    assert product["stock"] == before
    detail = api.get_order(result["order_id"])
    assert detail["status"] == "cancelled"
    assert detail["payment_status"] == "refunded"
    assert detail["shipments"] == []
    assert detail["items"][0]["status"] == "cancelled"
