"""Buyer order history, detail and cancellation routes."""

import logging

from common import db, validation
from common.auth_jwt import require_auth
from common.errors import AppError, Conflict, NotFound, ValidationError
from common.http import make_handler, parse_body, parse_query, query_int
from common.s3_urls import image_url

import repository as repo


logger = logging.getLogger()
PAGE_SIZE = 20

_PROCEDURE_ERRORS: dict[str, tuple[type[AppError], str]] = {
    "ORDER_NOT_FOUND": (NotFound, "This order does not exist"),
    "ORDER_NOT_CANCELLABLE": (Conflict, "This order can no longer be cancelled"),
}


def _order_id(event: dict) -> int:
    order_id = validation.path_id(event, "id")
    if order_id < 1:
        raise ValidationError("Invalid id", "id")
    return order_id


def list_orders(event):
    principal = require_auth(event)
    params = parse_query(event, {"page"})
    page = query_int(params, "page", default=1, min_value=1, max_value=1000)
    with db.transaction(db.CORE) as cur:
        total, rows = repo.list_orders(
            cur, user_id=principal.user_id, limit=PAGE_SIZE,
            offset=(page - 1) * PAGE_SIZE,
        )
    return 200, {
        "orders": rows,
        "page": page,
        "page_size": PAGE_SIZE,
        "total": total,
        "pages": max(1, -(-total // PAGE_SIZE)),
    }


def get_order(event):
    principal = require_auth(event)
    parse_query(event, set())
    order_id = _order_id(event)
    with db.transaction(db.CORE) as cur:
        order = repo.get_order(cur, user_id=principal.user_id, order_id=order_id)
        if order is None:
            raise NotFound("This order does not exist")
        items = repo.list_order_items(cur, user_id=principal.user_id, order_id=order_id)
        shipments = repo.list_shipments(cur, user_id=principal.user_id, order_id=order_id)
    with db.transaction(db.SECURE) as cur:
        payment_status = repo.get_payment_status(cur, order_id)
    return 200, {
        **order,
        "items": [
            {
                "product_id": row["product_id"],
                "name": row["name"],
                "quantity": row["quantity"],
                "unit_price": row["unit_price"],
                "status": row["status"],
                "image_url": image_url(row["image"]),
            }
            for row in items
        ],
        "shipments": shipments,
        "payment_status": payment_status,
    }


def cancel_order(event):
    principal = require_auth(event)
    parse_query(event, set())
    parse_body(event, set())
    order_id = _order_id(event)
    try:
        with db.transaction(db.CORE) as cur:
            was_paid = repo.cancel_order(cur, user_id=principal.user_id, order_id=order_id)
    except repo.ProcedureError as err:
        error_class, message = _PROCEDURE_ERRORS.get(
            err.code, (Conflict, "This order cannot be cancelled"),
        )
        raise error_class(message) from None

    refunded = False
    if was_paid:
        try:
            with db.transaction(db.SECURE) as cur:
                refunded = repo.refund_payment(cur, order_id) > 0
        except Exception:
            # The core procedure already committed, so report that cancellation
            # honestly and leave an operator-visible record for the mock refund.
            logger.exception("Refund failed for cancelled order %s", order_id)
    return 200, {"order_id": order_id, "status": "cancelled", "refunded": refunded}


lambda_handler = make_handler({
    "GET /orders": list_orders,
    "GET /orders/{id}": get_order,
    "POST /orders/{id}/cancel": cancel_order,
})
