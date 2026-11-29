"""Desktop tests for package C: seller API methods, "My products" and the product form (offscreen Qt).

Kept apart from tests/test_desktop.py so packages do not edit the same test file.
"""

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
import validation  # noqa: E402

BUYER = {"id": 1, "name": "Ana", "email": "ana@test.com", "role": "buyer", "seller_id": None}
SELLER = {"id": 10, "name": "Store", "email": "store@test.com", "role": "buyer", "seller_id": 3}

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 64
MAX_BYTES = 5 * 1024 * 1024

CATEGORIES = [
    {"id": 1, "parent_category_id": None, "name": "Electronics"},
    {"id": 2, "parent_category_id": 1, "name": "Phones"},
    {"id": 3, "parent_category_id": None, "name": "Books"},
    {"id": 4, "parent_category_id": 3, "name": "<b>Novels</b>"},
]


class FakeResponse:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body
        self.ok = 200 <= status < 300

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


def seller_product(pid, name, *, stock=4, is_active=True, images=None):
    return {"id": pid, "name": name, "description": "Warm light", "price": "250.50", "stock": stock,
            "available": stock > 0, "is_active": is_active, "category_id": 2, "average_rating": "0.0",
            "review_count": 0, "published_at": None, "images": images or []}


def image(iid, primary=False, sort_order=0):
    return {"id": iid, "url": None, "is_primary": primary, "sort_order": sort_order}


PRODUCTS = [seller_product(5, "<b>Lamp</b>"), seller_product(6, "Desk", stock=0, is_active=False)]


def make_client(monkeypatch, responses):
    """ApiClient whose API calls go to `responses` (a list or a router(method, url, params, json))."""
    sent = []

    def fake_request(self, method, url, json=None, headers=None, timeout=None, params=None):
        sent.append({"method": method, "url": url, "json": json, "headers": headers or {}, "params": params})
        if callable(responses):
            result = responses(method, url, params, json)
        else:
            result = responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(requests.Session, "request", fake_request)
    return ApiClient("https://api.example.com", Session()), sent


def fake_s3(monkeypatch, status=204):
    """Record pre-signed POST uploads instead of sending them."""
    posts = []

    def fake_post(self, url, **kwargs):
        posts.append({"url": url, "session_headers": dict(self.headers), **kwargs})
        return FakeResponse(status, None)

    monkeypatch.setattr(requests.Session, "post", fake_post)
    return posts


def seller_router(products=None):
    products = PRODUCTS if products is None else products

    def route(method, url, params, json):
        if url.endswith("/categories"):
            return FakeResponse(200, {"categories": CATEGORIES})
        if url.endswith("/products") and "/seller/" not in url:
            return FakeResponse(200, {"items": [], "page": 1, "page_size": 20, "total": 0, "pages": 1})
        if url.endswith("/cart"):
            return FakeResponse(200, {"items": [], "subtotal": "0.00", "total_quantity": 0, "item_count": 0})
        if url.endswith("/seller/products"):
            if method == "GET":
                return FakeResponse(200, {"items": products, "page": 1, "page_size": 20,
                                          "total": len(products), "pages": 1})
            return FakeResponse(201, {**seller_product(77, json["name"]), "price": json["price"],
                                      "stock": json["stock"], "category_id": json["category_id"]})
        if "/seller/products/" in url and method == "PATCH" and "/images" not in url:
            return FakeResponse(200, {**PRODUCTS[0], **json})
        raise AssertionError(f"unexpected request {method} {url}")
    return route


# ---------------------------------------------------------------- Qt helpers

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


def window(qapp, monkeypatch, user, router):
    from ui.main_window import MainWindow
    api, sent = make_client(monkeypatch, router)
    api.session.start("t", 3600, user)
    win = MainWindow(api)
    win.resize(1180, 760)
    win._enter_app()
    wait_for_tasks(qapp)
    return win, sent


def open_store(qapp, win):
    win.home.store_button.click()
    wait_for_tasks(qapp)
    return win.home.seller_products_page


def open_form(qapp, win, product=None):
    shell = win.home
    if product is None:
        shell.seller_products_page.new_button.click()
    else:
        shell.seller_products_page.edit_requested.emit(product)
    wait_for_tasks(qapp)
    assert shell.pages.currentWidget() is shell.seller_product_form
    return shell.seller_product_form


# ---------------------------------------------------------------- shell + list

def test_store_button_only_for_sellers(qapp, monkeypatch):
    buyer, _ = window(qapp, monkeypatch, BUYER, seller_router())
    assert not buyer.home.store_button.isVisibleTo(buyer.home)
    seller, _ = window(qapp, monkeypatch, SELLER, seller_router())
    assert seller.home.store_button.isVisibleTo(seller.home)


def test_list_loads_and_shows_names_as_plain_text(qapp, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel

    win, sent = window(qapp, monkeypatch, SELLER, seller_router())
    page = open_store(qapp, win)
    assert win.home.pages.currentWidget() is page
    request = next(s for s in sent if s["url"].endswith("/seller/products"))
    assert request["method"] == "GET" and request["params"] == {"page": 1}
    labels = page.rows_host.findChildren(QLabel)
    name = next(label for label in labels if label.text() == "<b>Lamp</b>")
    assert name.textFormat() == Qt.TextFormat.PlainText
    texts = {label.text() for label in labels}
    assert {"Active", "Inactive", "Out of stock", "$250.50", "Stock: 0"} <= texts
    assert page.status.text() == "2 products"


def test_list_search_sends_query(qapp, monkeypatch):
    win, sent = window(qapp, monkeypatch, SELLER, seller_router())
    page = open_store(qapp, win)
    page.search.setText("  lamp ")
    page.search_button.click()
    wait_for_tasks(qapp)
    assert sent[-1]["params"] == {"page": 1, "q": "lamp"}


def test_list_empty_message(qapp, monkeypatch):
    win, _ = window(qapp, monkeypatch, SELLER, seller_router(products=[]))
    page = open_store(qapp, win)
    assert page.empty.isVisibleTo(page)


# ---------------------------------------------------------------- form

def test_category_combo_has_only_subcategories(qapp, monkeypatch):
    win, _ = window(qapp, monkeypatch, SELLER, seller_router())
    open_store(qapp, win)
    form = open_form(qapp, win)
    combo = form.category
    data = [combo.itemData(i) for i in range(combo.count())]
    texts = [combo.itemText(i) for i in range(combo.count())]
    assert data == [None, 4, 2]
    assert texts[1:] == ["Books › <b>Novels</b>", "Electronics › Phones"]
    assert not form.active.isVisibleTo(form)
    assert not form.add_photo_button.isEnabled()  # photos need a saved product


def test_create_sends_only_allowed_fields(qapp, monkeypatch):
    win, sent = window(qapp, monkeypatch, SELLER, seller_router())
    open_store(qapp, win)
    form = open_form(qapp, win)
    form.category.setCurrentIndex(form.category.findData(2))
    form.name.input.setText("  Lamp  ")
    form.price.input.setText("250.5")
    form.stock.setValue(7)
    form.description.input.setPlainText("Warm light")
    form.save_button.click()
    wait_for_tasks(qapp)

    request = next(s for s in sent if s["method"] == "POST" and s["url"].endswith("/seller/products"))
    assert request["json"] == {"category_id": 2, "name": "Lamp", "price": "250.50", "stock": 7,
                               "description": "Warm light"}
    assert isinstance(request["json"]["price"], str)
    assert form.title.text() == "Edit product"
    assert form.add_photo_button.isEnabled()  # now the product exists


@pytest.mark.parametrize("field,value", [("name", ""), ("price", "1.234"), ("price", "0"), ("price", "abc")])
def test_create_validates_before_sending(qapp, monkeypatch, field, value):
    win, sent = window(qapp, monkeypatch, SELLER, seller_router())
    open_store(qapp, win)
    form = open_form(qapp, win)
    form.category.setCurrentIndex(form.category.findData(2))
    form.name.input.setText("Lamp")
    form.price.input.setText("10")
    getattr(form, field).input.setText(value)
    before = len(sent)
    form.save_button.click()
    wait_for_tasks(qapp)
    assert len(sent) == before
    assert getattr(form, field).error.isVisibleTo(form)


def test_create_requires_a_category(qapp, monkeypatch):
    win, sent = window(qapp, monkeypatch, SELLER, seller_router())
    open_store(qapp, win)
    form = open_form(qapp, win)
    form.name.input.setText("Lamp")
    form.price.input.setText("10")
    before = len(sent)
    form.save_button.click()
    assert len(sent) == before and form.category_error.isVisibleTo(form)


def test_server_field_error_is_shown_on_the_field(qapp, monkeypatch):
    base = seller_router()

    def route(method, url, params, json):
        if method == "POST" and url.endswith("/seller/products"):
            return FakeResponse(400, {"error": "validation_error", "field": "category_id",
                                      "message": "'category_id' must be an active subcategory"})
        return base(method, url, params, json)

    win, _ = window(qapp, monkeypatch, SELLER, route)
    open_store(qapp, win)
    form = open_form(qapp, win)
    form.category.setCurrentIndex(form.category.findData(2))
    form.name.input.setText("Lamp")
    form.price.input.setText("10")
    form.save_button.click()
    wait_for_tasks(qapp)
    assert "subcategory" in form.category_error.text() and form.save_button.isEnabled()


def test_edit_sends_only_changed_fields(qapp, monkeypatch):
    win, sent = window(qapp, monkeypatch, SELLER, seller_router())
    open_store(qapp, win)
    form = open_form(qapp, win, PRODUCTS[0])
    assert form.name.text() == "<b>Lamp</b>" and form.category.currentData() == 2
    assert form.active.isVisibleTo(form) and form.active.isChecked()

    before = len(sent)
    form.save_button.click()  # nothing changed: no request
    assert len(sent) == before and form.notice.text() == "Nothing to change."

    form.price.input.setText("250.5")  # same amount written differently: not a change
    form.stock.setValue(9)
    form.active.setChecked(False)
    form.save_button.click()
    wait_for_tasks(qapp)
    request = next(s for s in sent if s["method"] == "PATCH")
    assert request["url"].endswith("/seller/products/5")
    assert request["json"] == {"stock": 9, "is_active": False}


def test_buttons_disabled_while_saving(qapp, monkeypatch):
    win, _ = window(qapp, monkeypatch, SELLER, seller_router())
    open_store(qapp, win)
    form = open_form(qapp, win, PRODUCTS[0])
    form.stock.setValue(1)
    form.save_button.click()
    assert not form.save_button.isEnabled() and not form.add_photo_button.isEnabled()
    wait_for_tasks(qapp)
    assert form.save_button.isEnabled()


# ---------------------------------------------------------------- photos in the form

def test_add_photo_disabled_with_five_photos(qapp, monkeypatch):
    win, _ = window(qapp, monkeypatch, SELLER, seller_router())
    open_store(qapp, win)
    five = seller_product(5, "Lamp", images=[image(i, i == 1, i) for i in range(1, 6)])
    form = open_form(qapp, win, five)
    assert not form.add_photo_button.isEnabled()
    four = seller_product(5, "Lamp", images=[image(i, i == 1, i) for i in range(1, 5)])
    form = open_form(qapp, win, four)
    assert form.add_photo_button.isEnabled()


def test_photo_tiles_primary_label_and_actions(qapp, monkeypatch):
    from PySide6.QtWidgets import QLabel, QPushButton

    win, _ = window(qapp, monkeypatch, SELLER, seller_router())
    open_store(qapp, win)
    product = seller_product(5, "Lamp", images=[image(1, True, 0), image(2, False, 1)])
    form = open_form(qapp, win, product)
    calls = []
    form.api.set_primary_image = lambda pid, iid: calls.append(("primary", pid, iid)) or image(iid, True)
    form.api.delete_product_image = lambda pid, iid: calls.append(("delete", pid, iid)) or {"deleted": True}

    assert [lab.text() for lab in form.photos_widget.findChildren(QLabel)].count("Primary") == 1
    make_primary = [b for b in form.photos_widget.findChildren(QPushButton) if b.text() == "Make primary"]
    assert len(make_primary) == 1
    make_primary[0].click()
    wait_for_tasks(qapp)
    assert calls == [("primary", 5, 2)]
    assert [i["id"] for i in form._images if i["is_primary"]] == [2]

    form._remove_photo(2)  # removing the primary promotes the other one
    wait_for_tasks(qapp)
    assert calls[-1] == ("delete", 5, 2)
    assert [(i["id"], i["is_primary"]) for i in form._images] == [(1, True)]


def test_add_photo_reads_and_checks_the_file(qapp, monkeypatch, tmp_path):
    win, _ = window(qapp, monkeypatch, SELLER, seller_router())
    open_store(qapp, win)
    form = open_form(qapp, win, seller_product(5, "Lamp"))
    uploads = []
    form.api.add_product_image = lambda pid, data: uploads.append((pid, data)) or image(9, True, 0)

    fake = tmp_path / "fake.png"
    fake.write_bytes(b"<html>not an image</html>")
    form._choose_file = lambda: str(fake)
    form.add_photo_button.click()
    wait_for_tasks(qapp)
    assert uploads == [] and form.photos_message.isVisibleTo(form)

    empty = tmp_path / "empty.jpg"
    empty.write_bytes(b"")
    form._choose_file = lambda: str(empty)
    form.add_photo_button.click()
    assert uploads == []

    real = tmp_path / "photo.png"
    real.write_bytes(PNG)
    form._choose_file = lambda: str(real)
    form.add_photo_button.click()
    wait_for_tasks(qapp)
    assert uploads == [(5, PNG)]
    assert [i["id"] for i in form._images] == [9]

    form._choose_file = lambda: ""  # dialog cancelled
    form.add_photo_button.click()
    assert len(uploads) == 1


# ---------------------------------------------------------------- API client

def test_api_create_and_update_bodies(monkeypatch):
    from decimal import Decimal
    api, sent = make_client(monkeypatch, [FakeResponse(201, {}), FakeResponse(200, {})])
    api.session.start("t", 3600, SELLER)
    api.create_seller_product(category_id="2", name="Lamp", price=Decimal("250.50"), stock=3)
    assert sent[0]["json"] == {"category_id": 2, "name": "Lamp", "price": "250.50", "stock": 3}
    api.update_seller_product(5, {"price": Decimal("9.90"), "seller_id": 1, "average_rating": 5,
                                  "is_active": False})
    assert sent[1]["json"] == {"price": "9.90", "is_active": False}
    with pytest.raises(ApiError):
        api.update_seller_product(5, {"seller_id": 2})
    assert len(sent) == 2


def upload_responses():
    return [
        FakeResponse(200, {"url": "https://bucket.s3.amazonaws.com/",
                           "fields": {"key": "products/5/abc.png", "Content-Type": "image/png", "policy": "p"},
                           "key": "products/5/abc.png", "expires_in": 300}),
        FakeResponse(201, {"id": 9, "url": "https://signed.example/x", "is_primary": True, "sort_order": 0}),
    ]


@pytest.mark.parametrize("data,content_type", [(PNG, "image/png"), (JPG, "image/jpeg"), (WEBP, "image/webp")])
def test_add_product_image_uploads_to_s3_without_token(monkeypatch, data, content_type):
    api, sent = make_client(monkeypatch, upload_responses())
    posts = fake_s3(monkeypatch)
    api.session.start("secret-token", 3600, SELLER)

    result = api.add_product_image(5, data)

    assert result["id"] == 9
    assert sent[0]["url"].endswith("/seller/products/5/images/upload-url")
    assert sent[0]["json"] == {"content_type": content_type}
    assert len(posts) == 1
    post = posts[0]
    assert post["url"] == "https://bucket.s3.amazonaws.com/"
    assert post["data"] == {"key": "products/5/abc.png", "Content-Type": "image/png", "policy": "p"}
    assert post["files"]["file"] == ("image", data, content_type)
    assert "Authorization" not in post["session_headers"]
    assert "Authorization" not in (post.get("headers") or {})
    assert "secret-token" not in repr(post)
    assert sent[1]["url"].endswith("/seller/products/5/images")
    assert sent[1]["json"] == {"key": "products/5/abc.png"}
    assert sent[1]["headers"]["Authorization"] == "Bearer secret-token"


@pytest.mark.parametrize("data", [b"just some text, not an image", b"", PNG + b"\x00" * MAX_BYTES,
                                  b"GIF89a" + b"\x00" * 20])
def test_add_product_image_rejects_bad_files_without_requests(monkeypatch, data):
    api, sent = make_client(monkeypatch, upload_responses())
    posts = fake_s3(monkeypatch)
    api.session.start("t", 3600, SELLER)
    with pytest.raises(ApiError) as exc:
        api.add_product_image(5, data)
    assert exc.value.status == 400
    assert sent == [] and posts == []


def test_add_product_image_refuses_plain_http_upload_url(monkeypatch):
    responses = upload_responses()
    responses[0]._body["url"] = "http://bucket.s3.amazonaws.com/"
    api, sent = make_client(monkeypatch, responses)
    posts = fake_s3(monkeypatch)
    api.session.start("t", 3600, SELLER)
    with pytest.raises(ApiError):
        api.add_product_image(5, PNG)
    assert posts == [] and len(sent) == 1  # never confirmed


def test_add_product_image_s3_failure_is_not_confirmed(monkeypatch):
    api, sent = make_client(monkeypatch, upload_responses())
    fake_s3(monkeypatch, status=403)
    api.session.start("t", 3600, SELLER)
    with pytest.raises(ApiError) as exc:
        api.add_product_image(5, PNG)
    assert exc.value.code == "upload" and len(sent) == 1


def test_primary_and_delete_image_requests(monkeypatch):
    api, sent = make_client(monkeypatch, [FakeResponse(200, {}), FakeResponse(200, {})])
    api.session.start("t", 3600, SELLER)
    api.set_primary_image("5", "9")
    api.delete_product_image(5, 9)
    assert (sent[0]["method"], sent[0]["url"], sent[0]["json"]) == (
        "PATCH", "https://api.example.com/seller/products/5/images/9", {"is_primary": True})
    assert (sent[1]["method"], sent[1]["url"]) == ("DELETE", "https://api.example.com/seller/products/5/images/9")


# ---------------------------------------------------------------- client-side validation

@pytest.mark.parametrize("value,ok", [("250.50", True), ("1", True), ("99999999.99", True), ("0", False),
                                      ("-1", False), ("1.234", False), ("abc", False), ("100000000", False),
                                      ("NaN", False), ("", False)])
def test_price_validation(value, ok):
    assert (validation.price(value) is None) == ok


def test_other_product_validators():
    assert validation.product_name("") and validation.product_name("x" * 121)
    assert validation.product_name("Lamp") is None
    assert validation.stock(-1) and validation.stock(100001) and validation.stock(True) and validation.stock("5")
    assert validation.stock(0) is None and validation.stock(100000) is None
    assert validation.product_description("x" * 5001) and validation.product_description("ok") is None


# ---------------------------------------------------------------- local demo

def test_local_demo_seller_flow_without_network(monkeypatch):
    from local_demo_api import LocalDemoApi

    def no_network(*args, **kwargs):
        raise AssertionError("the local demo must not make HTTP requests")

    monkeypatch.setattr(requests.Session, "request", no_network)
    monkeypatch.setattr(requests.Session, "post", no_network)

    demo = LocalDemoApi(Session())
    demo.register(name="Ana", email="buyer@test.com", password="Secret123", account_type="buyer")
    with pytest.raises(ApiError) as exc:
        demo.get_seller_products()
    assert exc.value.status == 403

    demo.register(name="Store", email="store@test.com", password="Secret123", account_type="seller",
                  store_name="Shop")
    with pytest.raises(ApiError):
        demo.create_seller_product(category_id=1, name="Lamp", price="10", stock=1)  # root category
    product = demo.create_seller_product(category_id=2, name="Lamp", price="250.5", stock=3)
    assert product["price"] == "250.50" and product["is_active"] is True

    updated = demo.update_seller_product(product["id"], {"stock": 0, "is_active": False})
    assert updated["available"] is False and updated["is_active"] is False
    with pytest.raises(ApiError):
        demo.update_seller_product(product["id"], {"seller_id": 1})

    with pytest.raises(ApiError):
        demo.add_product_image(product["id"], b"not an image")
    first = demo.add_product_image(product["id"], PNG)
    assert first["is_primary"] is True and first["url"] is None
    for _ in range(4):
        demo.add_product_image(product["id"], JPG)
    with pytest.raises(ApiError) as exc:
        demo.add_product_image(product["id"], PNG)
    assert exc.value.status == 409

    second = demo.get_seller_products()["items"][0]["images"][1]
    demo.set_primary_image(product["id"], second["id"])
    demo.delete_product_image(product["id"], second["id"])
    images = demo.get_seller_products()["items"][0]["images"]
    assert len(images) == 4 and sum(i["is_primary"] for i in images) == 1
