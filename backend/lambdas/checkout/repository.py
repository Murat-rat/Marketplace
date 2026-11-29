"""SQL and DynamoDB operations for the authenticated checkout flow."""

import json
import os
import time

import boto3
from boto3.dynamodb.conditions import Attr, Key
import pymysql

_SIGNAL_ERROR = 1644
_table = None


class ProcedureError(Exception):
    """A business rule rejected the requested order."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _cart_table():
    global _table
    if _table is None:
        _table = boto3.resource("dynamodb").Table(
            os.environ.get("CART_TABLE_NAME", "t_shopping_cart")
        )
    return _table


def list_cart_items(user_id: int) -> list[dict]:
    now = int(time.time())
    table = _cart_table()
    args = {
        "KeyConditionExpression": Key("user_id").eq(user_id),
        "FilterExpression": Attr("expiration").gt(now),
        "ConsistentRead": True,
    }
    items = []
    while True:
        result = table.query(**args)
        items.extend(result.get("Items", []))
        if not result.get("LastEvaluatedKey") or len(items) >= 50:
            return items[:50]
        args["ExclusiveStartKey"] = result["LastEvaluatedKey"]


def clear_cart(user_id: int, items: list[dict]) -> None:
    table = _cart_table()
    with table.batch_writer() as batch:
        for item in items:
            batch.delete_item(Key={"user_id": user_id, "product_id": int(item["product_id"])})


def get_active_card(cur, *, user_id: int, card_id: int) -> dict | None:
    cur.execute(
        """SELECT id, gateway_token, last4, brand
           FROM cards WHERE id = %s AND user_id = %s AND is_active = TRUE""",
        (card_id, user_id),
    )
    return cur.fetchone()


def place_order(cur, *, user_id: int, address_id: int, items: list[dict]) -> tuple[int, object]:
    try:
        cur.execute(
            "CALL sp_place_order(%s, %s, %s, @checkout_order_id, @checkout_total)",
            (user_id, address_id, json.dumps(items)),
        )
    except pymysql.err.MySQLError as err:
        if err.args and err.args[0] == _SIGNAL_ERROR:
            raise ProcedureError(str(err.args[1])) from None
        raise
    cur.execute("SELECT @checkout_order_id AS order_id, @checkout_total AS total")
    row = cur.fetchone()
    return int(row["order_id"]), row["total"]


def mark_order_paid(cur, order_id: int) -> bool:
    cur.execute("UPDATE orders SET status = 'paid' WHERE id = %s AND status = 'pending'", (order_id,))
    if cur.rowcount != 1:
        return False
    cur.execute(
        "UPDATE order_items SET status = 'confirmed' WHERE order_id = %s AND status = 'pending'",
        (order_id,),
    )
    return True


def cancel_order(cur, *, order_id: int, user_id: int) -> None:
    try:
        cur.execute("CALL sp_cancel_order(%s, %s, @checkout_was_paid)", (order_id, user_id))
    except pymysql.err.MySQLError as err:
        if err.args and err.args[0] == _SIGNAL_ERROR:
            raise ProcedureError(str(err.args[1])) from None
        raise


def record_payment(cur, *, order_id: int, card_id: int, amount, reference: str, approved: bool) -> None:
    """One row per attempt: 'approved' (with paid_at) or 'rejected' (without)."""
    if approved:
        cur.execute(
            """INSERT INTO payments (order_id, card_id, method, amount, status, gateway_reference, paid_at)
               VALUES (%s, %s, 'card', %s, 'approved', %s, UTC_TIMESTAMP())""",
            (order_id, card_id, amount, reference),
        )
    else:
        cur.execute(
            """INSERT INTO payments (order_id, card_id, method, amount, status, gateway_reference)
               VALUES (%s, %s, 'card', %s, 'rejected', %s)""",
            (order_id, card_id, amount, reference),
        )


# ---------- per-user checkout lock (MySQL named lock; needs no table privileges) ----------

def _lock_name(user_id: int) -> str:
    return f"marketplace_checkout_{int(user_id)}"


def acquire_checkout_lock(cur, user_id: int) -> bool:
    """True if this connection now holds the user's checkout lock (no waiting)."""
    cur.execute("SELECT GET_LOCK(%s, 0) AS locked", (_lock_name(user_id),))
    row = cur.fetchone()
    return bool(row and row["locked"] == 1)


def release_checkout_lock(cur, user_id: int) -> None:
    cur.execute("SELECT RELEASE_LOCK(%s) AS released", (_lock_name(user_id),))
    cur.fetchone()


def mark_payment_refunded(cur, order_id: int) -> None:
    cur.execute(
        "UPDATE payments SET status = 'refunded' WHERE order_id = %s AND status = 'approved'",
        (order_id,),
    )
