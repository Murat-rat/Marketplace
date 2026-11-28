"""reviews Lambda tests: purchase check, one review per user, rating recompute, privacy.

DynamoDB is replaced by FakeReviewTable (same keys and conditions as t_review),
so the repository's DynamoDB code runs for real; MySQL calls are faked.
"""

import importlib.util
import json
import sys
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

from common.auth_jwt import issue_token

REVIEWS_DIR = Path(__file__).resolve().parents[1] / "backend" / "lambdas" / "reviews"
ANA, BETO, CARLA = 1, 2, 3          # ANA and BETO received product 7; CARLA did not
PRODUCT, MISSING = 7, 999
NAMES = {ANA: "Ana", BETO: "Beto", CARLA: "Carla"}


class FakeReviewTable:
    def __init__(self):
        self.rows = {}  # (product_id, review_id) -> item

    def put_item(self, Item, ReturnValues=None):
        key = (Item["product_id"], Item["review_id"])
        old = self.rows.get(key)
        self.rows[key] = {k: (Decimal(v) if isinstance(v, int) else v) for k, v in Item.items()}
        return {"Attributes": old} if old else {}

    def delete_item(self, Key, ConditionExpression=None):
        key = (Key["product_id"], Key["review_id"])
        if key not in self.rows:
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException", "Message": "x"}}, "DeleteItem")
        del self.rows[key]
        return {}

    def query(self, KeyConditionExpression, ConsistentRead=False, ExclusiveStartKey=None):
        product_id = KeyConditionExpression.get_expression()["values"][1]
        return {"Items": [dict(r) for (p, _), r in sorted(self.rows.items()) if p == product_id]}


def _load(name: str):
    sys.path.insert(0, str(REVIEWS_DIR))
    sys.modules.pop("repository", None)
    spec = importlib.util.spec_from_file_location(name, REVIEWS_DIR / f"{name.split('_')[1]}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    sys.path.remove(str(REVIEWS_DIR))
    return module


@pytest.fixture
def reviews(monkeypatch):
    handler = _load("reviews_handler")
    handler.table = FakeReviewTable()
    handler.ratings = []        # every UPDATE products SET average_rating ...
    handler.name_lookups = []

    @contextmanager
    def transaction(prefix):
        assert prefix == "CORE"  # reviews never touch RDS #2
        yield object()

    def get_first_names(cur, ids):
        handler.name_lookups.append(list(ids))
        return {i: NAMES[i] for i in ids if i in NAMES}

    monkeypatch.setattr(handler.db, "transaction", transaction)
    monkeypatch.setattr(handler.repo, "_table", handler.table)
    monkeypatch.setattr(handler.repo, "product_exists", lambda cur, pid: pid == PRODUCT)
    monkeypatch.setattr(handler.repo, "has_delivered_purchase",
                        lambda cur, uid, pid: pid == PRODUCT and uid in (ANA, BETO))
    monkeypatch.setattr(handler.repo, "get_first_names", get_first_names)
    monkeypatch.setattr(handler.repo, "update_rating",
                        lambda cur, pid, avg, count: handler.ratings.append((pid, avg, count)))
    return handler


def call(handler, route, *, user=ANA, product=PRODUCT, body=None, query=None, token=True, raw_id=None):
    headers = {}
    if token:
        headers["authorization"] = "Bearer " + issue_token(user, "buyer", None)[0]
    event = {
        "routeKey": route, "headers": headers, "queryStringParameters": query,
        "pathParameters": {"id": raw_id if raw_id is not None else str(product)},
        "body": json.dumps(body) if body is not None else None,
    }
    resp = handler.lambda_handler(event, None)
    return resp["statusCode"], json.loads(resp["body"])


def put(handler, body, **kwargs):
    return call(handler, "PUT /products/{id}/review", body=body, **kwargs)


def get(handler, **kwargs):
    return call(handler, "GET /products/{id}/reviews", **kwargs)


def delete(handler, **kwargs):
    return call(handler, "DELETE /products/{id}/review", **kwargs)


ROUTES = ["GET /products/{id}/reviews", "PUT /products/{id}/review", "DELETE /products/{id}/review"]


# ---------- auth and input ----------

@pytest.mark.parametrize("route", ROUTES)
def test_requires_login(reviews, route):
    assert call(reviews, route, body={"rating": 5}, token=False)[0] == 401
    assert reviews.table.rows == {}


@pytest.mark.parametrize("raw_id", ["abc", "-1", "7 OR 1=1", ""])
@pytest.mark.parametrize("route", ROUTES)
def test_rejects_bad_product_id(reviews, route, raw_id):
    assert call(reviews, route, body={"rating": 5}, raw_id=raw_id)[0] == 400


@pytest.mark.parametrize("body", [
    {},
    {"rating": 0},
    {"rating": 6},
    {"rating": "5"},
    {"rating": 4.5},
    {"rating": True},
    {"rating": 5, "comment": "x" * 1001},
    {"rating": 5, "comment": 123},
    {"rating": 5, "user_id": BETO},          # cannot write as someone else
    {"rating": 5, "review_id": "2"},
])
def test_rejects_bad_review_body(reviews, body):
    assert put(reviews, body)[0] == 400
    assert reviews.table.rows == {} and reviews.ratings == []


def test_get_rejects_unknown_parameters(reviews):
    assert get(reviews, query={"user_id": "2"})[0] == 400
    assert get(reviews, query={"page": "0"})[0] == 400


# ---------- writing ----------

def test_review_requires_delivered_purchase(reviews):
    status, body = put(reviews, {"rating": 5}, user=CARLA)
    assert status == 403 and "delivered" in body["message"]
    assert reviews.table.rows == {}


def test_missing_product_is_404(reviews):
    assert put(reviews, {"rating": 5}, product=MISSING)[0] == 404
    assert get(reviews, product=MISSING)[0] == 404


def test_create_then_edit_keeps_one_review(reviews):
    status, body = put(reviews, {"rating": 4, "comment": "  Good  "})
    assert status == 201 and body["comment"] == "Good"
    status, body = put(reviews, {"rating": 2})
    assert status == 200
    rows = list(reviews.table.rows.values())
    assert len(rows) == 1 and rows[0]["review_id"] == str(ANA) and int(rows[0]["rating"]) == 2
    assert "comment" not in rows[0]  # edited without a comment


def test_identity_comes_from_token(reviews):
    put(reviews, {"rating": 5}, user=BETO)
    assert list(reviews.table.rows) == [(PRODUCT, str(BETO))]


def test_average_and_count_recomputed(reviews):
    put(reviews, {"rating": 5}, user=ANA)
    put(reviews, {"rating": 4}, user=BETO)
    assert reviews.ratings[-1] == (PRODUCT, Decimal("4.5"), 2)
    put(reviews, {"rating": 2}, user=BETO)
    assert reviews.ratings[-1] == (PRODUCT, Decimal("3.5"), 2)
    delete(reviews, user=ANA)
    assert reviews.ratings[-1] == (PRODUCT, Decimal("2.0"), 1)
    delete(reviews, user=BETO)
    assert reviews.ratings[-1] == (PRODUCT, Decimal("0.0"), 0)


def test_delete_only_own_review(reviews):
    put(reviews, {"rating": 5}, user=ANA)
    assert delete(reviews, user=BETO)[0] == 404      # Beto has none; Ana's is untouched
    assert (PRODUCT, str(ANA)) in reviews.table.rows
    assert delete(reviews, user=ANA)[0] == 200
    assert reviews.table.rows == {}


# ---------- reading ----------

def test_list_shows_first_names_and_never_user_ids(reviews):
    reviews.repo.save_review(PRODUCT, ANA, 5, "<b>Great</b>", "2026-11-20T10:00:00+00:00")
    reviews.repo.save_review(PRODUCT, BETO, 3, None, "2026-11-25T10:00:00+00:00")
    status, body = get(reviews, user=CARLA)
    assert status == 200
    assert [r["author"] for r in body["reviews"]] == ["Beto", "Ana"]  # newest first
    assert body["reviews"][1]["comment"] == "<b>Great</b>"            # stored as typed; the app shows plain text
    assert body["can_review"] is False and body["my_review"] is None
    assert not any(r["is_mine"] for r in body["reviews"])
    text = json.dumps(body)
    assert "user_id" not in text and "review_id" not in text


def test_list_marks_my_review_and_permission(reviews):
    reviews.repo.save_review(PRODUCT, ANA, 4, "Nice", "2026-11-20T10:00:00+00:00")
    _, body = get(reviews, user=ANA)
    assert body["can_review"] is True
    assert body["my_review"] == {"rating": 4, "comment": "Nice"}
    assert body["reviews"][0]["is_mine"] is True


def test_list_pagination(reviews):
    for uid in range(100, 125):
        reviews.repo.save_review(PRODUCT, uid, 5, None, f"2026-11-{uid - 99:02d}T00:00:00+00:00")
    _, body = get(reviews, query={"page": "3"})
    assert body["total"] == 25 and body["pages"] == 3 and len(body["reviews"]) == 5
    assert all(r["author"] == "Customer" for r in body["reviews"])  # unknown names fall back
    assert len(reviews.name_lookups[-1]) == 5  # only this page's authors are looked up


# ---------- repository ----------

class FakeCursor:
    def __init__(self, results=None):
        self.executed = []
        self.results = list(results or [])

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def fetchone(self):
        return self.results.pop(0)

    def fetchall(self):
        return self.results.pop(0)


@pytest.fixture
def repo():
    return _load("reviews_repository")


def test_repo_purchase_check_is_scoped_to_the_user(repo):
    cur = FakeCursor(results=[{"1": 1}])
    assert repo.has_delivered_purchase(cur, ANA, PRODUCT) is True
    sql, params = cur.executed[0]
    assert "o.user_id = %s" in sql and "oi.status = 'delivered'" in sql and params == (ANA, PRODUCT)
    assert repo.has_delivered_purchase(FakeCursor(results=[None]), ANA, PRODUCT) is False


def test_repo_first_names_only(repo):
    cur = FakeCursor(results=[[{"id": 1, "name": "Ana María López"}]])
    assert repo.get_first_names(cur, [1, 2]) == {1: "Ana"}
    sql, params = cur.executed[0]
    assert "IN (%s, %s)" in sql and params == (1, 2)
    assert repo.get_first_names(FakeCursor(), []) == {}


def test_repo_rating_summary(repo):
    assert repo.rating_summary([]) == (Decimal("0.0"), 0)
    assert repo.rating_summary([{"rating": Decimal(5)}, {"rating": Decimal(4)}, {"rating": Decimal(4)}]) == \
        (Decimal("4.3"), 3)
    assert repo.rating_summary([{"rating": 1}, {"rating": 2}]) == (Decimal("1.5"), 2)


def test_repo_update_rating_is_parameterised(repo):
    cur = FakeCursor()
    repo.update_rating(cur, PRODUCT, Decimal("4.5"), 2)
    assert cur.executed[0][1] == (Decimal("4.5"), 2, PRODUCT)
