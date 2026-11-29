"""Desktop app tests: API client (with a fake HTTP layer) and screen flows (offscreen Qt)."""

import os
import sys
from pathlib import Path

import pytest
import requests

DESKTOP = Path(__file__).resolve().parents[1] / "desktop"
sys.path.insert(0, str(DESKTOP))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from api_client import ApiClient, ApiError  # noqa: E402
from session import Session  # noqa: E402
import config  # noqa: E402

USER = {"id": 1, "name": "Ana", "email": "ana@test.com", "role": "buyer", "seller_id": None}


class FakeResponse:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body
        self.ok = 200 <= status < 300

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


def empty_catalog(method, url, params):
    if url.endswith("/categories"):
        return FakeResponse(200, {"categories": []})
    if url.endswith("/products"):
        return FakeResponse(200, {"items": [], "page": 1, "page_size": 20, "total": 0, "pages": 1})
    return FakeResponse(404, {"error": "not_found", "message": "Not found"})


def make_client(monkeypatch, responses):
    sent = []

    def fake_request(self, method, url, json=None, headers=None, timeout=None, params=None):
        sent.append({"method": method, "url": url, "json": json, "headers": headers or {}, "params": params})
        if callable(responses):
            result = responses(method, url, params)
        elif responses:
            result = responses.pop(0)
        else:  # once the scripted answers run out, serve an empty catalog
            result = empty_catalog(method, url, params)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(requests.Session, "request", fake_request)
    return ApiClient("https://api.example.com", Session()), sent


# ---------- API client ----------

def test_login_starts_session(monkeypatch):
    api, sent = make_client(monkeypatch, [FakeResponse(200, {"token": "t", "expires_in": 3600, "user": USER})])
    api.login("ana@test.com", "Secreta123")
    assert api.session.active and api.session.user.name == "Ana"
    assert sent[0]["url"] == "https://api.example.com/login"
    assert "Authorization" not in sent[0]["headers"]


def test_server_error_message_and_field(monkeypatch):
    api, _ = make_client(monkeypatch, [FakeResponse(409, {"error": "conflict", "message": "Email taken", "field": "email"})])
    with pytest.raises(ApiError) as exc:
        api.register(name="Ana", email="a@b.co", password="Secreta123", account_type="buyer")
    assert (exc.value.status, exc.value.field, exc.value.message) == (409, "email", "Email taken")


def test_register_buyer_sends_no_store_fields(monkeypatch):
    api, sent = make_client(monkeypatch, [FakeResponse(201, {"token": "t", "expires_in": 3600, "user": USER})])
    api.register(name="Ana", email="a@b.co", password="Secreta123", account_type="buyer",
                 store_name="ignored")
    assert "store_name" not in sent[0]["json"] and "phone" not in sent[0]["json"]


@pytest.mark.parametrize("failure, code", [
    (requests.ConnectionError(), "network"),
    (requests.Timeout(), "network"),
    (FakeResponse(429, {"message": "Too Many Requests"}), "throttled"),
    (FakeResponse(502, None), "error"),
])
def test_network_and_gateway_failures(monkeypatch, failure, code):
    api, _ = make_client(monkeypatch, [failure])
    with pytest.raises(ApiError) as exc:
        api.login("a@b.co", "x")
    assert exc.value.code == code and exc.value.message


def test_expired_session_has_no_token():
    s = Session()
    s.start("t", 10, USER)  # shorter than the safety margin -> already expired
    assert not s.active and s.token is None


def test_config_refuses_plain_http(monkeypatch):
    monkeypatch.setenv("API_URL", "http://evil.example.com")
    with pytest.raises(RuntimeError):
        config.api_url()
    monkeypatch.setenv("API_URL", "https://ok.example.com/")
    assert config.api_url() == "https://ok.example.com"


# ---------- screens ----------

@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    from ui.theme import STYLESHEET
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLESHEET)
    return app


def wait_for_tasks(qapp):
    from PySide6.QtCore import QThreadPool
    QThreadPool.globalInstance().waitForDone(5000)
    for _ in range(5):
        qapp.processEvents()


def test_login_flow(qapp, monkeypatch):
    from ui.main_window import MainWindow
    api, _ = make_client(monkeypatch, [
        FakeResponse(401, {"error": "unauthorized", "message": "Invalid email or password, or the account is locked."}),
        FakeResponse(200, {"token": "t", "expires_in": 3600, "user": USER}),
    ])
    win = MainWindow(api)

    # Client-side validation blocks a bad email without calling the server.
    win.login.email.input.setText("not-an-email")
    win.login._on_submit()
    assert win.login.email.error.text()

    win.login.email.input.setText("ana@test.com")
    win.login.password.input.setText("wrong")
    win.login._on_submit()
    wait_for_tasks(qapp)
    assert "Invalid email" in win.login.error.text()
    assert win.login.password.text() == ""  # rejected password is cleared

    win.login.password.input.setText("Secreta123")
    win.login._on_submit()
    wait_for_tasks(qapp)
    assert win.stack.currentWidget() is win.home
    assert win.home.user_label.text() == "ana@test.com"
    assert win.home.badge.text() == "Buyer"

    win.home.logout_requested.emit()
    assert win.stack.currentWidget() is win.login and not api.session.active


def test_register_validation_and_server_field_error(qapp, monkeypatch):
    from ui.main_window import MainWindow
    api, sent = make_client(monkeypatch, [
        FakeResponse(409, {"error": "conflict", "message": "An account with this email already exists", "field": "email"}),
    ])
    win = MainWindow(api)
    win.login.go_register.emit()
    reg = win.register
    assert not reg.store_name.isVisibleTo(reg)

    reg.as_seller.setChecked(True)
    assert reg.store_name.isVisibleTo(reg)
    reg.name.input.setText("Ana Test")
    reg.email.input.setText("ana@test.com")
    reg.password.input.setText("Secreta123")
    reg.confirm.input.setText("Different1")
    reg._on_submit()
    assert reg.confirm.error.text() and reg.store_name.error.text()
    assert sent == []  # nothing sent while the form is invalid

    reg.confirm.input.setText("Secreta123")
    reg.store_name.input.setText("Ana's Shop")
    reg._on_submit()
    wait_for_tasks(qapp)
    assert sent[0]["json"]["account_type"] == "seller"
    assert "already exists" in reg.email.error.text()


# ---------- catalog screens ----------

CATEGORIES = [
    {"id": 1, "parent_category_id": None, "name": "Electronics"},
    {"id": 2, "parent_category_id": 1, "name": "Phones"},
    {"id": 3, "parent_category_id": None, "name": "Books"},
]


def product(pid, name, available=True):
    return {"id": pid, "name": name, "price": "99.50", "available": available, "stock": 3 if available else 0,
            "average_rating": "4.0", "review_count": 1, "category_id": 2,
            "seller": {"id": 1, "store_name": "Demo Store"}, "image_url": None}


EMPTY_CART = {"items": [], "subtotal": "0.00", "total_quantity": 0, "item_count": 0, "max_items": 50}
EMPTY_REVIEWS = {"reviews": [], "my_review": None, "can_review": False, "page": 1, "page_size": 10,
                 "total": 0, "pages": 1}


def catalog_router(expired=False):
    def route(method, url, params):
        if expired:
            return FakeResponse(401, {"error": "unauthorized", "message": "Missing or invalid authorization token"})
        if url.endswith("/categories"):
            return FakeResponse(200, {"categories": CATEGORIES})
        if url.endswith("/products"):
            items = [product(i, f"Item {i}", available=i % 2 == 0) for i in range(1, 6)]
            return FakeResponse(200, {"items": items, "page": params["page"], "page_size": 20, "total": 45, "pages": 3})
        if url.endswith("/cart"):
            return FakeResponse(200, EMPTY_CART)
        if url.endswith("/reviews"):
            return FakeResponse(200, EMPTY_REVIEWS)
        if "/products/" in url:
            return FakeResponse(200, {**product(4, "<b>Item 4</b>"), "description": "Nice", "published_at": None,
                                      "category_path": [{"id": 1, "name": "Electronics"}, {"id": 2, "name": "Phones"}],
                                      "seller": {"id": 1, "store_name": "Demo Store", "description": ""},
                                      "images": []})
        raise AssertionError(url)
    return route


def signed_in_window(qapp, monkeypatch, router):
    from ui.main_window import MainWindow
    api, sent = make_client(monkeypatch, router)
    api.session.start("t", 3600, USER)
    win = MainWindow(api)
    win.resize(1180, 760)
    win._enter_app()
    wait_for_tasks(qapp)
    return win, sent


def test_catalog_loads_tree_grid_and_pages(qapp, monkeypatch):
    win, sent = signed_in_window(qapp, monkeypatch, catalog_router())
    shell = win.home
    assert shell.tree.topLevelItemCount() == 3  # All products, Electronics, Books
    assert shell.tree.topLevelItem(1).child(0).text(0) == "Phones"
    assert len(shell.list_page._cards) == 5
    assert shell.list_page.page_label.text() == "Page 1 of 3"
    assert not shell.list_page.prev_btn.isEnabled() and shell.list_page.next_btn.isEnabled()

    shell.list_page.next_btn.click()
    wait_for_tasks(qapp)
    assert sent[-1]["params"]["page"] == 2


def test_category_and_search_send_filters(qapp, monkeypatch):
    win, sent = signed_in_window(qapp, monkeypatch, catalog_router())
    shell = win.home
    phones = shell.tree.topLevelItem(1).child(0)
    shell._on_category(phones, 0)
    wait_for_tasks(qapp)
    assert sent[-1]["params"]["category_id"] == 2

    shell.search.setText("  nova  ")
    shell._on_search()
    wait_for_tasks(qapp)
    assert sent[-1]["params"]["q"] == "nova" and sent[-1]["params"]["category_id"] == 2
    assert 'Results for "nova" in Phones' == shell.list_page.heading.text()


def test_open_product_detail_shows_text_safely(qapp, monkeypatch):
    from PySide6.QtCore import Qt
    win, _ = signed_in_window(qapp, monkeypatch, catalog_router())
    shell = win.home
    shell.list_page._cards[3].clicked.emit(4)
    wait_for_tasks(qapp)
    detail = shell.detail_page
    assert shell.pages.currentWidget() is detail
    assert detail.name.text() == "<b>Item 4</b>"
    assert detail.name.textFormat() == Qt.TextFormat.PlainText  # seller text is never rendered as HTML
    assert detail.breadcrumb.text() == "Electronics  ›  Phones"
    detail.back_requested.emit()
    assert shell.pages.currentWidget() is shell.list_page


def test_expired_session_returns_to_login(qapp, monkeypatch):
    win, _ = signed_in_window(qapp, monkeypatch, catalog_router(expired=True))
    assert win.stack.currentWidget() is win.login
    assert "expired" in win.login.notice.text()


def test_image_download_never_sends_token(monkeypatch):
    seen = {}

    class Resp:
        ok = True
        status_code = 200
        headers = {"Content-Type": "image/png"}
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def iter_content(self, n): yield b"png"

    def fake_get(self, url, **kwargs):
        seen["auth"] = self.headers.get("Authorization") or (kwargs.get("headers") or {}).get("Authorization")
        return Resp()

    monkeypatch.setattr(requests.Session, "get", fake_get)
    api = ApiClient("https://api.example.com", Session())
    api.session.start("secret-token", 3600, USER)
    assert api.download_image("https://bucket.s3.amazonaws.com/x.png") == b"png"
    assert seen["auth"] is None
    with pytest.raises(ApiError):
        api.download_image("http://insecure.example.com/x.png")


# ---------- cart screens ----------

CART = {
    "items": [
        {"product_id": 4, "name": "<i>Item 4</i>", "unit_price": "99.50", "quantity": 3, "stock": 3,
         "max_quantity": 3, "available": True, "line_total": "298.50"},
        {"product_id": 5, "name": "Gone", "unit_price": "10.00", "quantity": 1, "stock": 0,
         "max_quantity": 0, "available": False, "line_total": "10.00"},
    ],
    "subtotal": "298.50", "total_quantity": 4, "item_count": 2, "max_items": 50,
}


def cart_router(add_status=200):
    base = catalog_router()

    def route(method, url, params):
        if url.endswith("/cart"):
            return FakeResponse(200, CART)
        if url.endswith("/cart/items"):
            if add_status != 200:
                return FakeResponse(add_status, {"error": "conflict",
                                                 "message": "Your cart can hold up to 50 different products"})
            return FakeResponse(200, {"product_id": 4, "quantity": 1})
        if "/cart/items/" in url:
            return FakeResponse(200, {"product_id": 4, "quantity": 2})
        return base(method, url, params)
    return route


def test_add_to_cart_updates_counter_and_sends_only_the_id(qapp, monkeypatch):
    win, sent = signed_in_window(qapp, monkeypatch, cart_router())
    shell = win.home
    assert shell.cart_button.text() == "Cart (4)"
    shell.list_page._cards[3].add_button.click()
    wait_for_tasks(qapp)
    request = next(r for r in sent if r["url"].endswith("/cart/items"))
    assert request["method"] == "POST" and request["json"] == {"product_id": 4}
    assert shell.cart_button.text() == "Cart (5)"


def test_cart_page_rows_limits_and_safe_text(qapp, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel, QPushButton
    win, sent = signed_in_window(qapp, monkeypatch, cart_router())
    shell = win.home
    shell._open_cart()
    wait_for_tasks(qapp)
    page = shell.cart_page
    assert shell.pages.currentWidget() is page
    assert "Subtotal" in page.summary.text() and "298.50" in page.summary.text()
    labels = page.rows_host.findChildren(QLabel)
    name = next(label for label in labels if label.text() == "<i>Item 4</i>")
    assert name.textFormat() == Qt.TextFormat.PlainText  # seller text is never HTML
    plus_buttons = [b for b in page.rows_host.findChildren(QPushButton) if b.text() == "+"]
    assert plus_buttons and not any(b.isEnabled() for b in plus_buttons)  # at the limit / unavailable

    minus = next(b for b in page.rows_host.findChildren(QPushButton) if b.text() == "−")
    minus.click()
    wait_for_tasks(qapp)
    patch = next(r for r in sent if r["method"] == "PATCH")
    assert patch["url"].endswith("/cart/items/4") and patch["json"] == {"quantity": 2}


def test_add_to_cart_error_is_shown(qapp, monkeypatch):
    win, _ = signed_in_window(qapp, monkeypatch, cart_router(add_status=409))
    shell = win.home
    assert not shell.list_page._cards[0].add_button.isEnabled()  # out of stock: cannot even try
    shell.list_page._cards[1].add_button.click()
    wait_for_tasks(qapp)
    assert "50 different products" in shell.cart_feedback.text()
    assert shell.cart_button.text() == "Cart (4)"  # unchanged


def test_local_demo_never_uses_the_network(monkeypatch):
    from local_demo_api import LocalDemoApi

    def no_network(*args, **kwargs):
        raise AssertionError("the local demo must not make HTTP requests")

    monkeypatch.setattr(requests.Session, "request", no_network)
    demo = LocalDemoApi(Session())
    demo.login("ana@test.com", "anything")
    demo.add_to_cart(1)
    assert demo.get_cart()["total_quantity"] == 1


# ---------- account screens ----------

PROFILE = {"name": "<b>Ana</b>", "email": "ana@test.com", "phone": "5512345678", "seller": None}
ADDRESSES = [{"id": 1, "label": "<i>Home</i>", "address_line": "1 Main St",
              "city": "Mexico City", "postal_code": "01000", "is_default": True}]
CARDS = [{"id": 1, "holder_name": "Ana Test", "brand": "Visa", "last4": "1111", "expiry": "12/99"}]


def account_router():
    base = catalog_router()

    def route(method, url, params):
        if url.endswith("/account"):
            return FakeResponse(200, PROFILE)
        if url.endswith("/account/addresses"):
            if method == "GET":
                return FakeResponse(200, {"addresses": ADDRESSES})
            return FakeResponse(201, ADDRESSES[0])
        if "/account/addresses/" in url:
            return FakeResponse(200, ADDRESSES[0] if method == "PATCH" else {"id": 1, "removed": True})
        if url.endswith("/account/cards"):
            if method == "GET":
                return FakeResponse(200, {"cards": CARDS})
            return FakeResponse(201, CARDS[0])
        if "/account/cards/" in url:
            return FakeResponse(200, {"id": 1, "removed": True})
        return base(method, url, params)
    return route


# ---------- seller sales screen ----------

SELLER = {**USER, "id": 10, "email": "store@test.com", "seller_id": 3}


def sale(shipment_id, status, order_status="paid", name="Item 4"):
    return {"id": shipment_id, "status": status, "carrier": None, "tracking_number": None, "shipped_at": None,
            "order_id": 900 + shipment_id, "ordered_at": "2026-11-20T12:00:00", "order_status": order_status,
            "shipping_address": "<b>Main St 1</b>, Cuernavaca, 62000",
            "items": [{"product_id": 4, "name": name, "quantity": 2, "unit_price": "99.50",
                       "line_total": "199.00", "status": "confirmed"}],
            "total": "199.00"}


def sales_router(update_status=200, shipments=None):
    base = catalog_router()
    shipments = shipments if shipments is not None else [
        sale(1, "preparing", name="<i>Item 4</i>"), sale(2, "shipped", "shipped"), sale(3, "delivered", "delivered"),
    ]

    def route(method, url, params):
        if url.endswith("/sales"):
            return FakeResponse(200, {"shipments": shipments, "page": 1, "page_size": 20,
                                      "total": len(shipments), "pages": 1})
        if "/sales/shipments/" in url:
            if update_status != 200:
                return FakeResponse(update_status, {"error": "conflict",
                                                    "message": "This shipment cannot move to that status"})
            return FakeResponse(200, {"shipment_id": 1, "status": "shipped", "order_status": "shipped",
                                      "refunded": False})
        return base(method, url, params)
    return route


def test_account_page_loads_and_shows_user_text_safely(qapp, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel

    win, _ = signed_in_window(qapp, monkeypatch, account_router())
    shell = win.home
    shell.account_button.click()
    wait_for_tasks(qapp)
    page = shell.account_page
    assert shell.pages.currentWidget() is page
    assert page.profile_name.text() == "<b>Ana</b>"
    address = next(label for label in page.addresses_host.parentWidget().findChildren(QLabel)
                   if "<i>Home</i>" in label.text())
    assert address.textFormat() == Qt.TextFormat.PlainText
    assert any("•••• 1111" in label.text()
               for label in page.cards_host.parentWidget().findChildren(QLabel))


def test_account_profile_and_address_requests(qapp, monkeypatch):
    win, sent = signed_in_window(qapp, monkeypatch, account_router())
    win.home._open_account()
    wait_for_tasks(qapp)
    page = win.home.account_page

    page.profile_name.input.setText("Ana Maria")
    page.profile_phone.input.setText("")
    page.profile_save.click()
    wait_for_tasks(qapp)
    profile_request = next(item for item in sent if item["method"] == "PATCH" and item["url"].endswith("/account"))
    assert profile_request["json"] == {"name": "Ana Maria", "phone": None}

    page._new_address()
    page.address_line.input.setText("2 Main St")
    page.address_city.input.setText("Puebla")
    page.address_postal.input.setText("72000")
    page.address_default.setChecked(True)
    page.address_save.click()
    wait_for_tasks(qapp)
    address_request = next(item for item in sent if item["method"] == "POST" and item["url"].endswith("/account/addresses"))
    assert address_request["json"]["is_default"] is True
    assert address_request["json"]["address_line"] == "2 Main St"


def test_card_fields_are_masked_cleared_and_never_sent_elsewhere(qapp, monkeypatch):
    from PySide6.QtWidgets import QLineEdit

    win, sent = signed_in_window(qapp, monkeypatch, account_router())
    win.home._open_account()
    wait_for_tasks(qapp)
    page = win.home.account_page
    page.card_editor.show()
    assert page.card_number.input.echoMode() == QLineEdit.EchoMode.Password
    assert page.card_cvv.input.echoMode() == QLineEdit.EchoMode.Password
    page.card_holder.input.setText("Ana Test")
    page.card_number.input.setText("4111111111111111")
    page.card_expiry.input.setText("12/99")
    page.card_cvv.input.setText("123")
    page.card_save.click()
    assert page.card_number.text() == "" and page.card_cvv.text() == ""
    wait_for_tasks(qapp)
    card_request = next(item for item in sent if item["method"] == "POST" and item["url"].endswith("/account/cards"))
    assert card_request["json"] == {"holder_name": "Ana Test", "number": "4111111111111111",
                                    "expiry": "12/99", "cvv": "123"}
    assert all("4111111111111111" not in str(item) for item in sent if item is not card_request)


def test_card_form_normalizes_number_and_backslash_expiry(qapp, monkeypatch):
    win, sent = signed_in_window(qapp, monkeypatch, account_router())
    win.home._open_account()
    wait_for_tasks(qapp)
    page = win.home.account_page
    page.card_editor.show()
    page.card_holder.input.setText("Ana Test")
    page.card_number.input.setText("4111 1111 1111 1111")
    page.card_expiry.input.setText("12\\99")
    page.card_cvv.input.setText("123")
    page.card_save.click()
    wait_for_tasks(qapp)
    request = next(item for item in sent if item["method"] == "POST" and item["url"].endswith("/account/cards"))
    assert request["json"] == {"holder_name": "Ana Test", "number": "4111111111111111",
                               "expiry": "12/99", "cvv": "123"}


def test_local_demo_account_data_stays_in_memory(monkeypatch):
    from local_demo_api import LocalDemoApi

    def no_network(*args, **kwargs):
        raise AssertionError("the local demo must not make HTTP requests")

    monkeypatch.setattr(requests.Session, "request", no_network)
    demo = LocalDemoApi(Session())
    demo.register(name="Ana", email="ana@test.com", password="Secret123", account_type="buyer")
    demo.update_account(name="Ana Maria", phone=None)
    demo.add_address(label="Home", address_line="1 Main St", city="Mexico City",
                     postal_code="01000", is_default=True)
    card = demo.add_card(holder_name="Ana Maria", number="4111111111111111", expiry="12/99", cvv="123")
    assert demo.get_account()["name"] == "Ana Maria"
    assert demo.get_addresses()[0]["is_default"] is True
    assert card == {"id": 1, "holder_name": "Ana Maria", "brand": "Visa", "last4": "1111", "expiry": "12/99"}
    assert "4111111111111111" not in repr(demo._cards)


def seller_window(qapp, monkeypatch, router):
    from ui.main_window import MainWindow
    api, sent = make_client(monkeypatch, router)
    api.session.start("t", 3600, SELLER)
    win = MainWindow(api)
    win.resize(1180, 760)
    win._enter_app()
    wait_for_tasks(qapp)
    return win, sent


def open_sales(qapp, win):
    win.home.sales_button.click()
    wait_for_tasks(qapp)
    return win.home.sales_page


def buttons(page, text):
    from PySide6.QtWidgets import QPushButton
    return [b for b in page.rows_host.findChildren(QPushButton) if b.text() == text]


def test_sales_button_only_for_sellers(qapp, monkeypatch):
    win, _ = signed_in_window(qapp, monkeypatch, sales_router())
    assert not win.home.sales_button.isVisibleTo(win.home)
    seller, _ = seller_window(qapp, monkeypatch, sales_router())
    assert seller.home.sales_button.isVisibleTo(seller.home)


def test_sales_page_lists_shipments_as_plain_text(qapp, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel
    win, sent = seller_window(qapp, monkeypatch, sales_router())
    page = open_sales(qapp, win)
    assert win.home.pages.currentWidget() is page
    assert any(r["url"].endswith("/sales") and r["params"] == {"page": 1} for r in sent)
    labels = page.rows_host.findChildren(QLabel)
    for text in ("2 × <i>Item 4</i>", "Ship to: <b>Main St 1</b>, Cuernavaca, 62000"):
        label = next(label for label in labels if label.text() == text)
        assert label.textFormat() == Qt.TextFormat.PlainText  # buyer/seller text is never HTML
    # Only the allowed next moves are offered; delivered shipments have none.
    assert len(buttons(page, "Mark as shipped")) == 1
    assert len(buttons(page, "Mark in transit")) == 1
    assert len(buttons(page, "Mark as delivered")) == 1


def test_ship_requires_carrier_and_sends_it(qapp, monkeypatch):
    win, sent = seller_window(qapp, monkeypatch, sales_router())
    page = open_sales(qapp, win)
    buttons(page, "Mark as shipped")[0].click()
    confirm = buttons(page, "Confirm shipment")[0]
    confirm.click()
    assert not any("/sales/shipments/" in r["url"] for r in sent)  # blocked in the app

    from PySide6.QtWidgets import QLineEdit
    carrier, tracking = page.rows_host.findChildren(QLineEdit)[:2]
    carrier.setText(" DHL ")
    tracking.setText("1Z999")
    confirm.click()
    wait_for_tasks(qapp)
    request = next(r for r in sent if "/sales/shipments/" in r["url"])
    assert request["method"] == "POST" and request["url"].endswith("/sales/shipments/1/status")
    assert request["json"] == {"status": "shipped", "carrier": "DHL", "tracking": "1Z999"}
    assert "Shipment updated" in page.status.text()


def test_other_moves_send_only_the_status(qapp, monkeypatch):
    win, sent = seller_window(qapp, monkeypatch, sales_router())
    page = open_sales(qapp, win)
    buttons(page, "Mark in transit")[0].click()
    wait_for_tasks(qapp)
    request = next(r for r in sent if "/sales/shipments/" in r["url"])
    assert request["url"].endswith("/sales/shipments/2/status") and request["json"] == {"status": "in_transit"}


def test_return_asks_for_confirmation(qapp, monkeypatch):
    win, sent = seller_window(qapp, monkeypatch, sales_router())
    page = open_sales(qapp, win)
    monkeypatch.setattr(page, "_confirm_return", lambda: False)
    buttons(page, "Mark as returned")[0].click()
    wait_for_tasks(qapp)
    assert not any("/sales/shipments/" in r["url"] for r in sent)


def test_sales_status_filter(qapp, monkeypatch):
    win, sent = seller_window(qapp, monkeypatch, sales_router())
    page = open_sales(qapp, win)
    page.filter.setCurrentIndex(page.filter.findData("shipped"))
    wait_for_tasks(qapp)
    assert sent[-1]["params"] == {"page": 1, "status": "shipped"}


def test_sales_update_error_is_shown(qapp, monkeypatch):
    from PySide6.QtWidgets import QLabel
    win, _ = seller_window(qapp, monkeypatch, sales_router(update_status=409))
    page = open_sales(qapp, win)
    buttons(page, "Mark as delivered")[0].click()
    wait_for_tasks(qapp)
    assert any(label.text() == "This shipment cannot move to that status"
               for label in page.rows_host.findChildren(QLabel))


def test_local_demo_sales_flow(monkeypatch):
    from local_demo_api import LocalDemoApi

    monkeypatch.setattr(requests.Session, "request",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no network in demo")))
    demo = LocalDemoApi(Session())
    demo.login("buyer@test.com", "x")
    with pytest.raises(ApiError) as exc:
        demo.get_sales()
    assert exc.value.status == 403

    demo.register(name="Store", email="store@test.com", password="x", account_type="seller", store_name="S")
    first = demo.get_sales()["shipments"][0]
    with pytest.raises(ApiError):
        demo.update_shipment_status(first["id"], "shipped")  # carrier required
    result = demo.update_shipment_status(first["id"], "shipped", carrier="DHL", tracking="1Z")
    assert result["status"] == "shipped"
    assert demo.get_sales(status="preparing")["total"] == 0


# ---------- reviews on the product page ----------

def reviews_router(*, can_review=True, mine=None, save_status=200):
    base = catalog_router()
    reviews = [
        {"rating": 4, "comment": "<script>alert(1)</script> Nice", "publication_date": "2026-11-25T10:00:00+00:00",
         "author": "<b>Beto</b>", "is_mine": False},
    ]
    if mine:
        reviews.insert(0, {**mine, "publication_date": "2026-11-26T10:00:00+00:00", "author": "Ana", "is_mine": True})

    def route(method, url, params):
        if url.endswith("/reviews"):
            return FakeResponse(200, {"reviews": reviews, "my_review": mine, "can_review": can_review,
                                      "page": 1, "page_size": 10, "total": len(reviews), "pages": 1})
        if url.endswith("/review"):
            if save_status != 200:
                return FakeResponse(save_status, {"error": "forbidden", "message":
                                                  "You can review a product only after it has been delivered to you"})
            if method == "DELETE":
                return FakeResponse(200, {"deleted": True, "average_rating": "4.0", "review_count": 1})
            return FakeResponse(200, {"rating": 5, "comment": "", "average_rating": "4.5", "review_count": 2})
        return base(method, url, params)
    return route


def open_detail(qapp, monkeypatch, router):
    win, sent = signed_in_window(qapp, monkeypatch, router)
    win.home.list_page._cards[3].clicked.emit(4)
    wait_for_tasks(qapp)  # the product...
    wait_for_tasks(qapp)  # ...and then its reviews
    return win.home.detail_page, sent


def test_reviews_are_listed_as_plain_text(qapp, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel
    detail, sent = open_detail(qapp, monkeypatch, reviews_router(can_review=False))
    section = detail.reviews
    assert section.isVisibleTo(detail)
    assert any(r["url"].endswith("/products/4/reviews") for r in sent)
    labels = section.list_host.findChildren(QLabel)
    for text in ("<script>alert(1)</script> Nice", "<b>Beto</b>"):
        label = next(label for label in labels if label.text() == text)
        assert label.textFormat() == Qt.TextFormat.PlainText  # other users' text is never HTML
    assert not section.write_button.isVisibleTo(section)  # the server said this user cannot review


def test_write_review_sends_rating_and_comment(qapp, monkeypatch):
    detail, sent = open_detail(qapp, monkeypatch, reviews_router())
    section = detail.reviews
    assert section.write_button.text() == "Write a review"
    section.write_button.click()
    assert section.form.isVisibleTo(section) and not section.delete_button.isVisibleTo(section)
    section.rating_input.setCurrentIndex(section.rating_input.findData(5))
    section.comment_input.setPlainText("  Great phone  ")
    section.save_button.click()
    wait_for_tasks(qapp)
    request = next(r for r in sent if r["method"] == "PUT")
    assert request["url"].endswith("/products/4/review")
    assert request["json"] == {"rating": 5, "comment": "Great phone"}
    assert "4.5 (2)" in detail.rating.text()  # product rating refreshed from the server's answer
    assert not section.form.isVisibleTo(section)


def test_edit_prefills_and_delete_asks_first(qapp, monkeypatch):
    detail, sent = open_detail(qapp, monkeypatch, reviews_router(mine={"rating": 3, "comment": "Ok"}))
    section = detail.reviews
    assert section.write_button.text() == "Edit your review"
    section.write_button.click()
    assert section.rating_input.currentData() == 3 and section.comment_input.toPlainText() == "Ok"

    monkeypatch.setattr(section, "_confirm_delete", lambda: False)
    section.delete_button.click()
    wait_for_tasks(qapp)
    assert not any(r["method"] == "DELETE" for r in sent)

    monkeypatch.setattr(section, "_confirm_delete", lambda: True)
    section.delete_button.click()
    wait_for_tasks(qapp)
    assert any(r["method"] == "DELETE" and r["url"].endswith("/products/4/review") for r in sent)


def test_review_too_long_is_blocked_and_server_errors_shown(qapp, monkeypatch):
    detail, sent = open_detail(qapp, monkeypatch, reviews_router(save_status=403))
    section = detail.reviews
    section.write_button.click()
    section.comment_input.setPlainText("x" * 1001)
    section.save_button.click()
    assert not any(r["method"] == "PUT" for r in sent)
    assert "1000" in section.form_error.text()

    section.comment_input.setPlainText("fine")
    section.save_button.click()
    wait_for_tasks(qapp)
    assert "delivered" in section.form_error.text()
    assert section.form.isVisibleTo(section)  # the form stays open to retry


def test_local_demo_reviews_flow(monkeypatch):
    from local_demo_api import LocalDemoApi

    monkeypatch.setattr(requests.Session, "request",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no network in demo")))
    demo = LocalDemoApi(Session())
    demo.login("ana.lopez@test.com", "x")
    assert demo.get_reviews(1)["total"] == 2 and demo.get_reviews(1)["can_review"] is True
    with pytest.raises(ApiError) as exc:
        demo.save_review(3, 5)  # not "delivered" in the demo
    assert exc.value.status == 403
    result = demo.save_review(1, 3, "ok")
    assert result["review_count"] == 3 and result["average_rating"] == "4.0"
    assert demo.save_review(1, 5)["review_count"] == 3  # editing keeps one review per user
    assert demo.get_reviews(1)["my_review"]["rating"] == 5
    assert demo.delete_review(1)["review_count"] == 2


# ---------- checkout (cart page) ----------

BUYABLE_CART = {
    "items": [{"product_id": 4, "name": "Item 4", "unit_price": "99.50", "quantity": 2, "stock": 3,
               "max_quantity": 3, "available": True, "line_total": "199.00"}],
    "subtotal": "199.00", "total_quantity": 2, "item_count": 1, "max_items": 50,
}
SAVED_ADDRESSES = [{"id": 3, "label": "<b>Home</b>", "address_line": "1 Main St", "city": "Cuernavaca",
                    "postal_code": "62000", "is_default": True}]
SAVED_CARDS = [{"id": 5, "holder_name": "Ana", "brand": "Visa", "last4": "1111", "expiry": "12/30"}]


def checkout_router(*, checkout_status=201, cards=SAVED_CARDS, cart=BUYABLE_CART):
    base = catalog_router()

    def route(method, url, params):
        if url.endswith("/cart"):
            return FakeResponse(200, cart)
        if url.endswith("/account/addresses"):
            return FakeResponse(200, {"addresses": SAVED_ADDRESSES})
        if url.endswith("/account/cards"):
            return FakeResponse(200, {"cards": cards})
        if url.endswith("/checkout"):
            if checkout_status == 402:
                return FakeResponse(402, {"error": "payment_declined",
                                          "message": "The demo payment was declined. Your cart is unchanged"})
            return FakeResponse(checkout_status, {"order_id": 101, "status": "paid", "total": "199.00",
                                                  "payment_status": "approved", "payment_reference": "demo_x"})
        return base(method, url, params)
    return route


def open_cart(qapp, monkeypatch, router):
    win, sent = signed_in_window(qapp, monkeypatch, router)
    win.home._open_cart()
    wait_for_tasks(qapp)
    return win, win.home.cart_page, sent


def test_checkout_sends_only_ids_and_shows_success(qapp, monkeypatch):
    win, page, sent = open_cart(qapp, monkeypatch, checkout_router())
    assert page.checkout_button.isEnabled()
    page._place_order(3, 5)
    assert not page.checkout_button.isEnabled()  # no double submit while it runs
    wait_for_tasks(qapp)
    request = next(r for r in sent if r["url"].endswith("/checkout"))
    assert request["method"] == "POST" and request["json"] == {"address_id": 3, "card_id": 5}
    assert "Order #101" in win.home.payment_toast.text()


def test_declined_payment_message_and_retry(qapp, monkeypatch):
    _, page, _ = open_cart(qapp, monkeypatch, checkout_router(checkout_status=402))
    page._place_order(3, 5)
    wait_for_tasks(qapp)
    assert "declined" in page.status.text()
    assert page.checkout_button.isEnabled()  # the cart is kept, so the buyer can try another card


def test_checkout_needs_saved_card(qapp, monkeypatch):
    import ui.views.cart_page as cart_page
    shown = []
    monkeypatch.setattr(cart_page.QMessageBox, "information", lambda *args: shown.append(args[1]))
    _, page, sent = open_cart(qapp, monkeypatch, checkout_router(cards=[]))
    page.checkout_button.click()
    wait_for_tasks(qapp)
    assert shown and not any(r["url"].endswith("/checkout") for r in sent)


def test_checkout_disabled_with_unavailable_items(qapp, monkeypatch):
    _, page, _ = open_cart(qapp, monkeypatch, checkout_router(cart=CART))
    assert not page.checkout_button.isEnabled()
