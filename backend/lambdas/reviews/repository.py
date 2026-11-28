"""MySQL checks and DynamoDB operations for product reviews.

MySQL user app_reviews (RDS #1): SELECT on orders, order_items, products,
SELECT (id, name) on users, UPDATE (average_rating, review_count) on products.

DynamoDB table t_review: partition key product_id (Number), sort key review_id
(String). review_id is str(user_id), so a user has at most one review per
product and editing it is a plain overwrite.
"""

import os
from decimal import ROUND_HALF_UP, Decimal

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

_table = None


class ReviewNotFound(Exception):
    """The caller has no review for this product."""


# ------------------------------------------------------------------ MySQL

def product_exists(cur, product_id: int) -> bool:
    cur.execute("SELECT id FROM products WHERE id = %s AND is_active = TRUE", (product_id,))
    return cur.fetchone() is not None


def has_delivered_purchase(cur, user_id: int, product_id: int) -> bool:
    """True if one of the user's own orders delivered this product to them."""
    cur.execute(
        """SELECT 1
             FROM order_items oi
             JOIN orders o ON o.id = oi.order_id
            WHERE o.user_id = %s AND oi.product_id = %s AND oi.status = 'delivered'
            LIMIT 1""",
        (user_id, product_id),
    )
    return cur.fetchone() is not None


def get_first_names(cur, user_ids: list[int]) -> dict[int, str]:
    """Only the first name is ever shown next to a review."""
    if not user_ids:
        return {}
    placeholders = ", ".join(["%s"] * len(user_ids))  # only "%s" markers, never values
    cur.execute(f"SELECT id, name FROM users WHERE id IN ({placeholders})", tuple(user_ids))
    return {int(row["id"]): (row["name"] or "").split(" ")[0] for row in cur.fetchall()}


def update_rating(cur, product_id: int, average: Decimal, count: int) -> None:
    cur.execute(
        "UPDATE products SET average_rating = %s, review_count = %s WHERE id = %s",
        (average, count, product_id),
    )


# ------------------------------------------------------------------ DynamoDB

def _review_table():
    global _table
    if _table is None:
        name = os.environ.get("REVIEWS_TABLE_NAME", "t_review")
        _table = boto3.resource("dynamodb").Table(name)
    return _table


def list_reviews(product_id: int) -> list[dict]:
    """Every review of a product (one per buyer, so the list stays small)."""
    args = {"KeyConditionExpression": Key("product_id").eq(product_id), "ConsistentRead": True}
    items: list[dict] = []
    while True:
        result = _review_table().query(**args)
        items.extend(result.get("Items", []))
        if "LastEvaluatedKey" not in result:
            return items
        args["ExclusiveStartKey"] = result["LastEvaluatedKey"]


def save_review(product_id: int, user_id: int, rating: int, comment: str | None, published_at: str) -> bool:
    """Create or overwrite the user's review. Returns True if it was new."""
    item = {
        "product_id": product_id,
        "review_id": str(user_id),
        "user_id": user_id,
        "rating": rating,
        "publication_date": published_at,
    }
    if comment:
        item["comment"] = comment
    result = _review_table().put_item(Item=item, ReturnValues="ALL_OLD")
    return "Attributes" not in result


def delete_review(product_id: int, user_id: int) -> None:
    try:
        _review_table().delete_item(
            Key={"product_id": product_id, "review_id": str(user_id)},
            ConditionExpression="attribute_exists(review_id)",
        )
    except ClientError as err:
        if err.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise ReviewNotFound from None
        raise


def rating_summary(reviews: list[dict]) -> tuple[Decimal, int]:
    """(average rounded to one decimal, count): fits products.average_rating DECIMAL(2,1)."""
    if not reviews:
        return Decimal("0.0"), 0
    total = sum(int(r["rating"]) for r in reviews)
    average = (Decimal(total) / len(reviews)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return average, len(reviews)
