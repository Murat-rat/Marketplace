"""seller Lambda tests: auth, ownership (no IDOR), validation, photos and S3 cleanup.

The repository is replaced by an in-memory fake database and storage by a fake
S3 ({key: bytes}), so nothing here needs AWS or MySQL.
"""

import copy
import hashlib
import importlib.util
import json
import sys
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import pytest

from common.auth_jwt import issue_token

SELLER_DIR = Path(__file__).resolve().parents[1] / "backend" / "lambdas" / "seller"

HEX = "0123456789abcdef0123456789abcdef"
OTHER_HEX = "fedcba9876543210fedcba9876543210"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 32
MAX_BYTES = 5 * 1024 * 1024


def _product(pid, seller_id, *, stock=5, is_active=True, category_id=2, name=None):
    return {
        "id": pid, "seller_id": seller_id, "category_id": category_id, "name": name or f"Product {pid}",
        "description": None, "price": Decimal("100.00"), "stock": stock, "is_active": is_active,
        "average_rating": Decimal("4.0"), "review_count": 3, "published_at": None,
    }


class FakeDB:
    def __init__(self):
        self.sellers = {1: True, 2: True, 3: False}
        # id -> (parent_id, is_active)
        self.categories = {1: (None, True), 2: (1, True), 3: (1, False), 4: (None, False), 5: (4, True)}
        self.products = {
            10: _product(10, 1),
            11: _product(11, 1, stock=0, is_active=False, name="Hidden 100%_\\ thing"),
            20: _product(20, 2),
        }
        self.images = {
            100: {"id": 100, "product_id": 10, "url": f"products/10/{HEX}.jpg", "is_primary": True, "sort_order": 0},
            101: {"id": 101, "product_id": 10, "url": "catalog/phones/shared.jpg", "is_primary": False, "sort_order": 1},
            102: {"id": 102, "product_id": 10, "url": "https://example.com/seed.jpg", "is_primary": False, "sort_order": 2},
            200: {"id": 200, "product_id": 20, "url": f"products/20/{HEX}.png", "is_primary": True, "sort_order": 0},
        }
        self.next_id = 1000
        self.search_calls = []

    def snapshot(self):
        return copy.deepcopy((self.products, self.images))

    def _new_id(self):
        self.next_id += 1
        return self.next_id

    # ----- same signatures as repository.py -----

    def seller_is_active(self, cur, seller_id):
        return self.sellers.get(seller_id, False)

    def category_is_valid(self, cur, category_id):
        cat = self.categories.get(category_id)
        if cat is None or not cat[1] or cat[0] is None:
            return False
        return self.categories[cat[0]][1]

    def search_products(self, cur, seller_id, *, like, limit, offset):
        self.search_calls.append({"like": like, "limit": limit, "offset": offset})
        rows = [dict(p) for p in self.products.values() if p["seller_id"] == seller_id]
        return len(rows), rows[offset:offset + limit]

    def images_for_products(self, cur, seller_id, product_ids):
        own = {pid for pid in product_ids if self.products.get(pid, {}).get("seller_id") == seller_id}
        rows = [dict(i) for i in self.images.values() if i["product_id"] in own]
        return sorted(rows, key=lambda i: (i["product_id"], not i["is_primary"], i["sort_order"], i["id"]))

    def get_product(self, cur, product_id, seller_id):
        p = self.products.get(product_id)
        return dict(p) if p and p["seller_id"] == seller_id else None

    def insert_product(self, cur, seller_id, *, category_id, name, description, price, stock):
        pid = self._new_id()
        self.products[pid] = {**_product(pid, seller_id, stock=stock, category_id=category_id, name=name),
                              "description": description, "price": price, "review_count": 0,
                              "average_rating": Decimal("0.0")}
        return pid

    def update_product(self, cur, product_id, seller_id, changes):
        p = self.products[product_id]
        assert p["seller_id"] == seller_id
        p.update(changes)

    def list_images(self, cur, product_id, seller_id, *, lock=False):
        return self.images_for_products(cur, seller_id, [product_id])

    def image_key_exists(self, cur, key):
        return any(i["url"] == key for i in self.images.values())

    def get_image(self, cur, image_id, product_id, seller_id):
        img = self.images.get(image_id)
        if img is None or img["product_id"] != product_id:
            return None
        if self.products[product_id]["seller_id"] != seller_id:
            return None
        return dict(img)

    def insert_image(self, cur, product_id, key, *, is_primary, sort_order):
        iid = self._new_id()
        self.images[iid] = {"id": iid, "product_id": product_id, "url": key,
                            "is_primary": is_primary, "sort_order": sort_order}
        return iid

    def set_primary(self, cur, product_id, image_id):
        for img in self.images.values():
            if img["product_id"] == product_id:
                img["is_primary"] = img["id"] == image_id

    def delete_image(self, cur, product_id, image_id):
        del self.images[image_id]

    def promote_first_image(self, cur, product_id):
        rest = sorted((i for i in self.images.values() if i["product_id"] == product_id),
                      key=lambda i: (i["sort_order"], i["id"]))
        if rest:
            rest[0]["is_primary"] = True

    def primaries(self, product_id):
        return [i["id"] for i in self.images.values() if i["product_id"] == product_id and i["is_primary"]]


class FakeStorage:
    MAX_BYTES = MAX_BYTES
    POST_EXPIRES_SECONDS = 300

    def __init__(self):
        self.bucket_name = "test-bucket"
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.deleted: list[str] = []
        self.calls: list[str] = []
        self.fail_delete = False

    def put(self, key, data, content_type):
        self.objects[key] = (data, content_type)

    def bucket(self):
        return self.bucket_name

    def presigned_post(self, key, content_type):
        self.calls.append("presigned_post")
        return {"url": "https://test-bucket.s3.amazonaws.com/",
                "fields": {"key": key, "Content-Type": content_type, "policy": "x", "x-amz-signature": "y"}}

    def head(self, key):
        self.calls.append("head")
        if key not in self.objects:
            return None
        data, ct = self.objects[key]
        return {"size": len(data), "content_type": ct}

    def read_head(self, key, n=16):
        self.calls.append("read_head")
        return self.objects[key][0][:n]

    def delete(self, key):
        self.calls.append("delete")
        if self.fail_delete:
            raise RuntimeError("S3 down")
        self.deleted.append(key)
        self.objects.pop(key, None)


def _fake_image_url(stored):
    if not stored:
        return None
    if stored.startswith("https://"):
        return stored
    return "https://signed.test/" + hashlib.sha256(stored.encode()).hexdigest()[:16]


@pytest.fixture
def seller(monkeypatch):
    sys.path.insert(0, str(SELLER_DIR))
    for name in ("repository", "storage"):
        sys.modules.pop(name, None)
    spec = importlib.util.spec_from_file_location("seller_handler", SELLER_DIR / "handler.py")
    handler = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(handler)
    sys.path.remove(str(SELLER_DIR))
    for name in ("repository", "storage"):
        sys.modules.pop(name, None)

    @contextmanager
    def transaction(prefix):
        assert prefix == "CORE"  # the seller Lambda must never touch RDS #2
        yield object()

    monkeypatch.setattr(handler.db, "transaction", transaction)
    fake_db = FakeDB()
    for name in dir(FakeDB):
        if not name.startswith("_") and hasattr(handler.repo, name):
            monkeypatch.setattr(handler.repo, name, getattr(fake_db, name))
    fake_storage = FakeStorage()
    monkeypatch.setattr(handler, "storage", fake_storage)
    monkeypatch.setattr(handler, "image_url", _fake_image_url)
    handler.fake_db = fake_db
    handler.fake_storage = fake_storage
    return handler


TOKENS = {
    "seller1": (10, "buyer", 1),
    "seller2": (20, "buyer", 2),
    "inactive": (30, "buyer", 3),
    "buyer": (1, "buyer", None),
}


def call(handler, route, *, who="seller1", path=None, body=None, query=None):
    headers = {}
    if who:
        headers["authorization"] = "Bearer " + issue_token(*TOKENS[who])[0]
    event = {"routeKey": route, "headers": headers, "pathParameters": path,
             "queryStringParameters": query, "body": json.dumps(body) if body is not None else None}
    resp = handler.lambda_handler(event, None)
    return resp["statusCode"], json.loads(resp["body"])


VALID_PRODUCT = {"category_id": 2, "name": "Lamp", "description": "Warm light", "price": "250.50", "stock": 7}


def routes_for(pid, image_id):
    """(route, path, body) for every route, pointing at product `pid` / image `image_id`."""
    p = {"id": str(pid)}
    pi = {"id": str(pid), "image_id": str(image_id)}
    return [
        ("GET /seller/products", None, None),
        ("POST /seller/products", None, VALID_PRODUCT),
        ("PATCH /seller/products/{id}", p, {"stock": 1}),
        ("POST /seller/products/{id}/images/upload-url", p, {"content_type": "image/png"}),
        ("POST /seller/products/{id}/images", p, {"key": f"products/{pid}/{OTHER_HEX}.png"}),
        ("PATCH /seller/products/{id}/images/{image_id}", pi, {"is_primary": True}),
        ("DELETE /seller/products/{id}/images/{image_id}", pi, None),
    ]


# ---------------------------------------------------------------- auth

@pytest.mark.parametrize("route,path,body", routes_for(10, 100))
def test_requires_token(seller, route, path, body):
    assert call(seller, route, who=None, path=path, body=body)[0] == 401


@pytest.mark.parametrize("route,path,body", routes_for(10, 100))
def test_buyer_without_store_is_forbidden(seller, route, path, body):
    assert call(seller, route, who="buyer", path=path, body=body)[0] == 403


@pytest.mark.parametrize("route,path,body", routes_for(10, 100))
def test_inactive_store_is_forbidden(seller, route, path, body):
    before = seller.fake_db.snapshot()
    assert call(seller, route, who="inactive", path=path, body=body)[0] == 403
    assert seller.fake_db.snapshot() == before


# ---------------------------------------------------------------- ownership

@pytest.mark.parametrize("route,path,body", routes_for(20, 200)[2:])
def test_other_sellers_product_is_404_and_unchanged(seller, route, path, body):
    seller.fake_storage.put(f"products/20/{OTHER_HEX}.png", PNG, "image/png")
    before = seller.fake_db.snapshot()
    status, _ = call(seller, route, path=path, body=body)
    assert status == 404
    assert seller.fake_db.snapshot() == before
    assert seller.fake_storage.deleted == []
    assert seller.fake_storage.calls == []


def test_list_and_create_only_touch_own_store(seller):
    _, body = call(seller, "GET /seller/products")
    assert {i["id"] for i in body["items"]} == {10, 11}
    status, created = call(seller, "POST /seller/products", body=VALID_PRODUCT)
    assert status == 201
    assert seller.fake_db.products[created["id"]]["seller_id"] == 1


def test_image_of_another_product_is_404(seller):
    # Image 200 belongs to product 20; asking for it through own product 10 must fail.
    path = {"id": "10", "image_id": "200"}
    before = seller.fake_db.snapshot()
    assert call(seller, "PATCH /seller/products/{id}/images/{image_id}", path=path, body={"is_primary": True})[0] == 404
    assert call(seller, "DELETE /seller/products/{id}/images/{image_id}", path=path)[0] == 404
    assert seller.fake_db.snapshot() == before
    assert seller.fake_storage.deleted == []


# ---------------------------------------------------------------- products: validation

@pytest.mark.parametrize("field", ["average_rating", "review_count", "seller_id", "published_at", "user_id"])
def test_forbidden_fields(seller, field):
    before = seller.fake_db.snapshot()
    assert call(seller, "POST /seller/products", body={**VALID_PRODUCT, field: 1})[0] == 400
    assert call(seller, "PATCH /seller/products/{id}", path={"id": "10"}, body={"name": "X", field: 1})[0] == 400
    assert seller.fake_db.snapshot() == before


@pytest.mark.parametrize("change", [
    {"stock": -1}, {"stock": 100001}, {"stock": "5"}, {"stock": True}, {"stock": 1.5},
    {"price": 0}, {"price": -1}, {"price": 1.234}, {"price": "abc"}, {"price": 100000000},
    {"name": ""}, {"name": "x" * 121}, {"name": None}, {"description": "x" * 5001},
])
def test_rejects_bad_values(seller, change):
    before = seller.fake_db.snapshot()
    assert call(seller, "POST /seller/products", body={**VALID_PRODUCT, **change})[0] == 400
    assert call(seller, "PATCH /seller/products/{id}", path={"id": "10"}, body=change)[0] == 400
    assert seller.fake_db.snapshot() == before


@pytest.mark.parametrize("value", ["true", 1, 0, None])
def test_is_active_must_be_a_real_boolean(seller, value):
    status, body = call(seller, "PATCH /seller/products/{id}", path={"id": "10"}, body={"is_active": value})
    assert status == 400 and body["field"] == "is_active"


def test_empty_patch_is_rejected(seller):
    assert call(seller, "PATCH /seller/products/{id}", path={"id": "10"}, body={})[0] == 400


@pytest.mark.parametrize("category_id", [1, 3, 5, 999])  # root, inactive, inactive parent, missing
def test_category_must_be_an_active_subcategory(seller, category_id):
    status, body = call(seller, "POST /seller/products", body={**VALID_PRODUCT, "category_id": category_id})
    assert status == 400 and body["field"] == "category_id"
    status, body = call(seller, "PATCH /seller/products/{id}", path={"id": "10"},
                        body={"category_id": category_id})
    assert status == 400 and body["field"] == "category_id"
    assert seller.fake_db.products[10]["category_id"] == 2


def test_create_product(seller):
    status, body = call(seller, "POST /seller/products", body={**VALID_PRODUCT, "stock": 0})
    assert status == 201
    assert body["name"] == "Lamp" and body["price"] == "250.50"
    assert body["available"] is False and body["is_active"] is True and body["images"] == []
    assert seller.fake_db.products[body["id"]]["price"] == Decimal("250.50")


def test_patch_product(seller):
    status, body = call(seller, "PATCH /seller/products/{id}", path={"id": "10"},
                        body={"stock": 0, "is_active": False, "description": "", "price": 99.9})
    assert status == 200
    assert body["stock"] == 0 and body["available"] is False and body["is_active"] is False
    stored = seller.fake_db.products[10]
    assert stored["description"] is None and stored["price"] == Decimal("99.9")
    assert stored["review_count"] == 3  # untouched


def test_patch_description_null_clears_it(seller):
    seller.fake_db.products[10]["description"] = "old"
    assert call(seller, "PATCH /seller/products/{id}", path={"id": "10"}, body={"description": None})[0] == 200
    assert seller.fake_db.products[10]["description"] is None


# ---------------------------------------------------------------- products: list

def test_list_includes_inactive_and_out_of_stock_and_hides_keys(seller):
    status, body = call(seller, "GET /seller/products")
    assert status == 200
    assert body["page"] == 1 and body["page_size"] == 20 and body["total"] == 2 and body["pages"] == 1
    items = {i["id"]: i for i in body["items"]}
    assert items[11]["is_active"] is False and items[11]["available"] is False
    images = items[10]["images"]
    assert [i["id"] for i in images] == [100, 101, 102]
    assert images[0]["is_primary"] is True
    raw = json.dumps(body)
    assert "products/10/" not in raw and "catalog/phones" not in raw
    assert images[2]["url"] == "https://example.com/seed.jpg"


def test_list_search_is_escaped(seller):
    call(seller, "GET /seller/products", query={"q": " 100%_\\ ", "page": "2"})
    assert seller.fake_db.search_calls[-1] == {"like": "%100\\%\\_\\\\%", "limit": 20, "offset": 20}


@pytest.mark.parametrize("query", [{"page": "0"}, {"page": "1001"}, {"page": "x"}, {"page_size": "5"},
                                   {"seller_id": "2"}, {"q": "x" * 121}])
def test_list_rejects_bad_query(seller, query):
    assert call(seller, "GET /seller/products", query=query)[0] == 400
    assert seller.fake_db.search_calls == []


# ---------------------------------------------------------------- images: upload URL

def test_upload_url(seller):
    status, body = call(seller, "POST /seller/products/{id}/images/upload-url", path={"id": "10"},
                        body={"content_type": "image/webp"})
    assert status == 200
    assert body["key"].startswith("products/10/") and body["key"].endswith(".webp")
    assert body["expires_in"] == 300 and body["fields"]["key"] == body["key"]


@pytest.mark.parametrize("content_type", ["image/gif", "text/html", "image/svg+xml", "", None, 5])
def test_upload_url_rejects_content_type(seller, content_type):
    status, _ = call(seller, "POST /seller/products/{id}/images/upload-url", path={"id": "10"},
                     body={"content_type": content_type})
    assert status == 400
    assert seller.fake_storage.calls == []


def _fill_to_five(seller, pid=10):
    while len([i for i in seller.fake_db.images.values() if i["product_id"] == pid]) < 5:
        seller.fake_db.insert_image(None, pid, f"products/{pid}/{seller.fake_db.next_id:032x}.jpg",
                                    is_primary=False, sort_order=9)


def test_upload_url_limit(seller):
    _fill_to_five(seller)
    status, _ = call(seller, "POST /seller/products/{id}/images/upload-url", path={"id": "10"},
                     body={"content_type": "image/png"})
    assert status == 409
    assert seller.fake_storage.calls == []


def test_upload_url_without_bucket_is_503(seller):
    seller.fake_storage.bucket_name = None
    status, body = call(seller, "POST /seller/products/{id}/images/upload-url", path={"id": "10"},
                        body={"content_type": "image/png"})
    assert status == 503 and body["error"] == "service_unavailable"


# ---------------------------------------------------------------- images: confirm

def confirm(seller, key, pid=11):
    return call(seller, "POST /seller/products/{id}/images", path={"id": str(pid)}, body={"key": key})


@pytest.mark.parametrize("key", [
    f"products/20/{HEX}.png",              # another product's folder
    f"products/1/{HEX}.png",               # prefix trick: 1 vs 11
    f"products/11/../20/{HEX}.png",
    f"products/11/{HEX}.png/../x.png",
    f"products/11/{HEX}.gif",
    f"products/11/{HEX}.PNG",
    f"products/11/{HEX[:-1]}.png",
    f"products/11/{HEX.upper()}.png",
    f"catalog/phones/{HEX}.png",
    f"https://evil.example/products/11/{HEX}.png",
    f"products/11/{HEX}.png\n",
    "",
])
def test_confirm_rejects_bad_keys_without_touching_s3(seller, key):
    assert confirm(seller, key)[0] == 400
    assert seller.fake_storage.calls == []


def test_confirm_rejects_non_string_key(seller):
    assert confirm(seller, 123)[0] == 400
    assert seller.fake_storage.calls == []


def test_confirm_missing_object(seller):
    assert confirm(seller, f"products/11/{HEX}.png")[0] == 400
    assert seller.fake_storage.deleted == []


@pytest.mark.parametrize("data,content_type,ext", [
    (b"this is just text, not an image", "image/png", "png"),
    (PNG, "image/png", "jpg"),               # PNG bytes with a .jpg key
    (JPG, "image/jpeg", "webp"),
    (PNG, "text/html", "png"),               # wrong stored Content-Type
    (b"", "image/png", "png"),               # empty
    (PNG + b"\x00" * MAX_BYTES, "image/png", "png"),  # over 5 MB
])
def test_confirm_bad_content_is_deleted(seller, data, content_type, ext):
    key = f"products/11/{HEX}.{ext}"
    seller.fake_storage.put(key, data, content_type)
    assert confirm(seller, key)[0] == 400
    assert seller.fake_storage.deleted == [key]
    assert not any(i["url"] == key for i in seller.fake_db.images.values())


@pytest.mark.parametrize("data,content_type,ext", [
    (PNG, "image/png", "png"), (JPG, "image/jpeg", "jpg"), (WEBP, "image/webp", "webp"),
])
def test_confirm_first_image_becomes_primary(seller, data, content_type, ext):
    key = f"products/11/{HEX}.{ext}"
    seller.fake_storage.put(key, data, content_type)
    status, body = confirm(seller, key)
    assert status == 201
    assert body["is_primary"] is True and body["sort_order"] == 0
    assert key not in json.dumps(body)  # pre-signed link, not the raw key
    stored = seller.fake_db.images[body["id"]]
    assert stored["url"] == key and stored["product_id"] == 11
    assert seller.fake_storage.deleted == []


def test_confirm_second_image_is_not_primary(seller):
    key = f"products/10/{OTHER_HEX}.png"
    seller.fake_storage.put(key, PNG, "image/png")
    status, body = confirm(seller, key, pid=10)
    assert status == 201 and body["is_primary"] is False and body["sort_order"] == 3
    assert seller.fake_db.primaries(10) == [100]


def test_confirm_sixth_image_is_rejected_and_deleted(seller):
    _fill_to_five(seller)
    key = f"products/10/{OTHER_HEX}.png"
    seller.fake_storage.put(key, PNG, "image/png")
    assert confirm(seller, key, pid=10)[0] == 409
    assert seller.fake_storage.deleted == [key]
    assert len([i for i in seller.fake_db.images.values() if i["product_id"] == 10]) == 5


def test_confirm_registered_key_is_409_and_not_deleted(seller):
    key = f"products/10/{HEX}.jpg"  # image 100
    seller.fake_storage.put(key, JPG, "image/jpeg")
    assert confirm(seller, key, pid=10)[0] == 409
    assert seller.fake_storage.deleted == []


def test_confirm_without_bucket_is_503(seller):
    seller.fake_storage.bucket_name = None
    assert confirm(seller, f"products/11/{HEX}.png")[0] == 503


# ---------------------------------------------------------------- images: make primary

def test_make_primary(seller):
    status, body = call(seller, "PATCH /seller/products/{id}/images/{image_id}",
                        path={"id": "10", "image_id": "102"}, body={"is_primary": True})
    assert status == 200 and body["is_primary"] is True
    assert seller.fake_db.primaries(10) == [102]
    assert seller.fake_db.primaries(20) == [200]  # other products untouched


@pytest.mark.parametrize("body", [{"is_primary": False}, {"is_primary": "true"}, {"is_primary": 1}, {},
                                  {"is_primary": True, "sort_order": 0}])
def test_make_primary_rejects_other_bodies(seller, body):
    status, _ = call(seller, "PATCH /seller/products/{id}/images/{image_id}",
                     path={"id": "10", "image_id": "102"}, body=body)
    assert status == 400
    assert seller.fake_db.primaries(10) == [100]


# ---------------------------------------------------------------- images: delete

def delete(seller, image_id, pid=10):
    return call(seller, "DELETE /seller/products/{id}/images/{image_id}",
                path={"id": str(pid), "image_id": str(image_id)})


def test_delete_own_upload_removes_object_and_promotes_next(seller):
    assert delete(seller, 100)[0] == 200
    assert 100 not in seller.fake_db.images
    assert seller.fake_storage.deleted == [f"products/10/{HEX}.jpg"]
    assert seller.fake_db.primaries(10) == [101]  # lowest sort_order left


@pytest.mark.parametrize("image_id", [101, 102])  # shared "catalog/..." key, seed https URL
def test_delete_seed_image_keeps_s3_object(seller, image_id):
    assert delete(seller, image_id)[0] == 200
    assert image_id not in seller.fake_db.images
    assert seller.fake_storage.deleted == [] and seller.fake_storage.calls == []
    assert seller.fake_db.primaries(10) == [100]


def test_delete_never_removes_objects_of_another_product_folder(seller):
    # A row of product 10 pointing into product 20's folder (e.g. bad seed data).
    seller.fake_db.images[103] = {"id": 103, "product_id": 10, "url": f"products/20/{HEX}.png",
                                  "is_primary": False, "sort_order": 3}
    assert delete(seller, 103)[0] == 200
    assert seller.fake_storage.deleted == []


def test_delete_s3_failure_still_succeeds(seller, caplog):
    seller.fake_storage.fail_delete = True
    assert delete(seller, 100)[0] == 200
    assert 100 not in seller.fake_db.images
    assert "products/10/" not in caplog.text


def test_delete_own_upload_without_bucket_is_503_and_unchanged(seller):
    seller.fake_storage.bucket_name = None
    before = seller.fake_db.snapshot()
    assert delete(seller, 100)[0] == 503
    assert seller.fake_db.snapshot() == before


def test_bad_path_ids(seller):
    assert call(seller, "PATCH /seller/products/{id}", path={"id": "10 OR 1=1"}, body={"stock": 1})[0] == 400
    assert delete(seller, "1;DROP")[0] == 400


# ---------------------------------------------------------------- repository SQL

class RecordingCursor:
    def __init__(self, rows=None):
        self.executed = []
        self.rows = rows or []
        self.lastrowid = 77

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def fetchone(self):
        return {"total": 0}

    def fetchall(self):
        return self.rows


@pytest.fixture
def repo():
    spec = importlib.util.spec_from_file_location("seller_repository", SELLER_DIR / "repository.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_update_uses_only_whitelisted_columns_as_parameters(repo):
    cur = RecordingCursor()
    evil = "x'; UPDATE products SET seller_id = 2; --"
    repo.update_product(cur, 5, 1, {"is_active": False, "name": evil, "price": Decimal("9.99")})
    sql, params = cur.executed[0]
    assert sql == "UPDATE products SET name = %s, price = %s, is_active = %s WHERE id = %s AND seller_id = %s"
    assert params == (evil, Decimal("9.99"), False, 5, 1)
    assert evil not in sql


@pytest.mark.parametrize("changes", [{}, {"average_rating": 5}, {"seller_id": 2},
                                     {"name = 'x', seller_id": 2}, {"name": "ok", "published_at": None}])
def test_update_rejects_columns_outside_whitelist(repo, changes):
    cur = RecordingCursor()
    with pytest.raises(ValueError):
        repo.update_product(cur, 5, 1, changes)
    assert cur.executed == []


def test_insert_never_writes_rating_columns(repo):
    cur = RecordingCursor()
    assert repo.insert_product(cur, 1, category_id=2, name="n", description=None,
                               price=Decimal("1.00"), stock=0) == 77
    sql, params = cur.executed[0]
    for column in ("average_rating", "review_count", "published_at"):
        assert column not in sql
    assert params == (1, 2, "n", None, Decimal("1.00"), 0)


def test_search_and_images_are_parameterised(repo):
    cur = RecordingCursor()
    repo.search_products(cur, 3, like="%a\\%%", limit=20, offset=40)
    assert all("%a" not in sql for sql, _ in cur.executed)
    assert cur.executed[1][1] == (3, "%a\\%%", 20, 40)
    cur = RecordingCursor()
    repo.images_for_products(cur, 3, [10, 11, 12])
    sql, params = cur.executed[0]
    assert "IN (%s, %s, %s)" in sql and params == (3, 10, 11, 12)
    assert repo.images_for_products(RecordingCursor(), 3, []) == []
