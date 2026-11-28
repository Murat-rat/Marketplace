"""reviews Lambda: product reviews.

GET    /products/{id}/reviews?page=   reviews of a product (any signed-in user)
PUT    /products/{id}/review          {rating, comment?}: create or edit your own
DELETE /products/{id}/review          delete your own

Uses MySQL user app_reviews (RDS #1) and the DynamoDB table t_review.
Only a user whose own order delivered the product may write a review. Other
users' ids are never returned: a review shows only its author's first name.
"""

import datetime as dt

from common import db, validation
from common.auth_jwt import require_auth
from common.errors import Forbidden, NotFound
from common.http import make_handler, parse_body, parse_query, query_int

import repository as repo

PAGE_SIZE = 10
MAX_COMMENT = 1000
_NO_PRODUCT = "This product does not exist or is no longer available"


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def _recompute_rating(product_id: int) -> tuple:
    """Rebuild the product's average and count from all of its reviews."""
    average, count = repo.rating_summary(repo.list_reviews(product_id))
    with db.transaction(db.CORE) as cur:
        repo.update_rating(cur, product_id, average, count)
    return average, count


def _public(review: dict, names: dict[int, str], caller_id: int) -> dict:
    author_id = int(review["user_id"])
    return {
        "rating": int(review["rating"]),
        "comment": review.get("comment", ""),
        "publication_date": review["publication_date"],
        "author": names.get(author_id) or "Customer",
        "is_mine": author_id == caller_id,
    }


def list_reviews(event):
    principal = require_auth(event)
    product_id = validation.path_id(event, "id")
    params = parse_query(event, {"page"})
    page = query_int(params, "page", default=1, min_value=1, max_value=1000)

    with db.transaction(db.CORE) as cur:
        if not repo.product_exists(cur, product_id):
            raise NotFound(_NO_PRODUCT)
        can_review = repo.has_delivered_purchase(cur, principal.user_id, product_id)

    reviews = sorted(repo.list_reviews(product_id), key=lambda r: r["publication_date"], reverse=True)
    page_items = reviews[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]
    mine = next((r for r in reviews if int(r["user_id"]) == principal.user_id), None)

    author_ids = sorted({int(r["user_id"]) for r in page_items})
    if author_ids:
        with db.transaction(db.CORE) as cur:
            names = repo.get_first_names(cur, author_ids)
    else:
        names = {}

    return 200, {
        "reviews": [_public(r, names, principal.user_id) for r in page_items],
        "my_review": {"rating": int(mine["rating"]), "comment": mine.get("comment", "")} if mine else None,
        "can_review": can_review,
        "page": page,
        "page_size": PAGE_SIZE,
        "total": len(reviews),
        "pages": max(1, -(-len(reviews) // PAGE_SIZE)),
    }


def save_review(event):
    principal = require_auth(event)
    product_id = validation.path_id(event, "id")
    body = parse_body(event, {"rating", "comment"})
    rating = validation.integer(body, "rating", min_value=1, max_value=5)
    comment = validation.string(body, "comment", max_len=MAX_COMMENT, required=False)

    with db.transaction(db.CORE) as cur:
        if not repo.product_exists(cur, product_id):
            raise NotFound(_NO_PRODUCT)
        if not repo.has_delivered_purchase(cur, principal.user_id, product_id):
            raise Forbidden("You can review a product only after it has been delivered to you")

    created = repo.save_review(product_id, principal.user_id, rating, comment, _now_iso())
    average, count = _recompute_rating(product_id)
    return (201 if created else 200), {
        "rating": rating, "comment": comment or "", "average_rating": average, "review_count": count,
    }


def delete_review(event):
    principal = require_auth(event)
    product_id = validation.path_id(event, "id")
    try:
        repo.delete_review(product_id, principal.user_id)
    except repo.ReviewNotFound:
        raise NotFound("You have not reviewed this product") from None
    average, count = _recompute_rating(product_id)
    return 200, {"deleted": True, "average_rating": average, "review_count": count}


lambda_handler = make_handler({
    "GET /products/{id}/reviews": list_reviews,
    "PUT /products/{id}/review": save_review,
    "DELETE /products/{id}/review": delete_review,
})
