"""sales Lambda: a seller sees and ships their own sales.

GET  /sales?status=&page=               shipments with the caller's items
POST /sales/shipments/{id}/status       {status, carrier?, tracking?}

Uses MySQL users app_sales (RDS #1) and app_sales_s (RDS #2, payments only).
Every route requires an active seller profile; the seller id comes from the JWT.
Shipment, item and order statuses change only through sp_update_shipment_status.
"""

import logging
from decimal import Decimal

from common import db, validation
from common.auth_jwt import require_auth
from common.errors import AppError, Conflict, Forbidden, NotFound, ValidationError
from common.http import make_handler, parse_body, parse_query, query_int

import repository as repo

logger = logging.getLogger()

PAGE_SIZE = 20
NEW_STATUSES = {"shipped", "in_transit", "delivered", "returned"}

# Stored procedure error code -> (error class, message shown to the seller).
_PROCEDURE_ERRORS: dict[str, tuple[type[AppError], str]] = {
    "SHIPMENT_NOT_FOUND": (NotFound, "This shipment does not exist"),
    "ORDER_NOT_PAID": (Conflict, "This order has not been paid or is already closed"),
    "INVALID_TRANSITION": (Conflict, "This shipment cannot move to that status"),
    "INVALID_STATUS": (ValidationError, "Invalid shipment status"),
    "CARRIER_REQUIRED": (ValidationError, "Carrier and tracking number are required to ship"),
    "SELLER_INACTIVE": (Forbidden, "Your store is not active"),
}


def _shipment(row: dict, items: list[dict]) -> dict:
    lines = [
        {
            "product_id": item["product_id"],
            "name": item["name"],
            "quantity": item["quantity"],
            "unit_price": item["unit_price"],
            "line_total": Decimal(str(item["unit_price"])) * item["quantity"],
            "status": item["status"],
        }
        for item in items
    ]
    return {
        "id": row["id"],
        "status": row["status"],
        "carrier": row["carrier"],
        "tracking_number": row["tracking_number"],
        "shipped_at": row["shipped_at"],
        "order_id": row["order_id"],
        "ordered_at": row["ordered_at"],
        "order_status": row["order_status"],
        "shipping_address": row["shipping_address"],
        "items": lines,
        "total": sum((line["line_total"] for line in lines), Decimal("0.00")),
    }


def list_sales(event):
    principal = require_auth(event, seller=True)
    params = parse_query(event, {"status", "page"})
    status = params.get("status") or None
    if status is not None and status not in repo.SHIPMENT_STATUSES:
        raise ValidationError(f"'status' must be one of: {', '.join(repo.SHIPMENT_STATUSES)}", "status")
    page = query_int(params, "page", default=1, min_value=1, max_value=1000)

    with db.transaction(db.CORE) as cur:
        total, rows = repo.list_shipments(
            cur, seller_id=principal.seller_id, status=status,
            limit=PAGE_SIZE, offset=(page - 1) * PAGE_SIZE,
        )
        items = repo.list_items(cur, seller_id=principal.seller_id, shipment_ids=[r["id"] for r in rows])

    by_shipment: dict[int, list[dict]] = {}
    for item in items:
        by_shipment.setdefault(item["shipment_id"], []).append(item)

    return 200, {
        "shipments": [_shipment(row, by_shipment.get(row["id"], [])) for row in rows],
        "page": page,
        "page_size": PAGE_SIZE,
        "total": total,
        "pages": max(1, -(-total // PAGE_SIZE)),
    }


def update_status(event):
    principal = require_auth(event, seller=True)
    shipment_id = validation.path_id(event, "id")
    body = parse_body(event, {"status", "carrier", "tracking"})
    status = validation.choice(body, "status", NEW_STATUSES)
    carrier = validation.string(body, "carrier", max_len=50, required=False)
    tracking = validation.string(body, "tracking", max_len=30, required=False)
    if status == "shipped":
        if carrier is None or tracking is None:
            raise ValidationError("Carrier and tracking number are required to ship", "carrier")
    elif carrier is not None or tracking is not None:
        raise ValidationError("Carrier and tracking number are only sent when shipping", "carrier")

    # The procedure manages its own transaction; nothing else is open here.
    with db.transaction(db.CORE) as cur:
        try:
            order_status = repo.update_shipment_status(
                cur, seller_id=principal.seller_id, shipment_id=shipment_id,
                status=status, carrier=carrier, tracking=tracking,
            )
        except repo.ProcedureError as err:
            error_class, message = _PROCEDURE_ERRORS.get(err.code, (Conflict, "This change is not allowed"))
            raise error_class(message) from None
        order_id = repo.get_order_id(cur, seller_id=principal.seller_id, shipment_id=shipment_id)

    refunded = False
    if order_status == "cancelled" and order_id is not None:
        # Everything in the order came back: give the buyer their money back.
        # The shipment change is already committed, so a failure here is logged
        # for the owner to fix by hand instead of hiding the seller's update.
        try:
            with db.transaction(db.SECURE) as scur:
                refunded = repo.refund_order_payment(scur, order_id) > 0
        except Exception:
            logger.exception("Refund failed for order %s", order_id)

    return 200, {"shipment_id": shipment_id, "status": status, "order_status": order_status, "refunded": refunded}


lambda_handler = make_handler({
    "GET /sales": list_sales,
    "POST /sales/shipments/{id}/status": update_status,
})
