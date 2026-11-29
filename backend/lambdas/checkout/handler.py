"""Create and approve a marketplace order using a saved demo payment method."""

import logging

from common import db, validation
from common.auth_jwt import require_auth
from common.errors import AppError, Conflict, NotFound, ValidationError
from common.http import make_handler, parse_body
from common.mock_gateway import charge_saved_card

import repository as repo

logger = logging.getLogger()

_PROCEDURE_ERRORS: dict[str, tuple[type[AppError], str]] = {
    "INVALID_INPUT": (ValidationError, "Choose a valid shipping address and cart"),
    "INVALID_ITEMS": (ValidationError, "Your cart contains invalid quantities"),
    "USER_NOT_FOUND": (NotFound, "Your account is unavailable"),
    "ADDRESS_NOT_FOUND": (NotFound, "Choose one of your saved addresses"),
    "OWN_PRODUCT": (Conflict, "You cannot buy your own products"),
    "PRODUCT_UNAVAILABLE": (Conflict, "A product in your cart is no longer available"),
    "OUT_OF_STOCK": (Conflict, "There is not enough stock for a product in your cart"),
    "TOTAL_TOO_LARGE": (Conflict, "The order total is too large to process"),
}


def checkout(event):
    principal = require_auth(event)
    body = parse_body(event, {"address_id", "card_id"})
    address_id = validation.integer(body, "address_id", min_value=1, max_value=2**31 - 1)
    card_id = validation.integer(body, "card_id", min_value=1, max_value=2**31 - 1)

    cart_items = repo.list_cart_items(principal.user_id)
    if not cart_items:
        raise Conflict("Your cart is empty")
    items = [
        {"product_id": int(item["product_id"]), "quantity": int(item["quantity"])}
        for item in cart_items
    ]

    with db.transaction(db.SECURE) as scur:
        card = repo.get_active_card(scur, user_id=principal.user_id, card_id=card_id)
    if card is None:
        raise NotFound("Choose one of your saved payment cards")

    try:
        # The stored procedure reserves stock and creates a pending order.
        with db.transaction(db.CORE) as cur:
            order_id, total = repo.place_order(
                cur, user_id=principal.user_id, address_id=address_id, items=items,
            )
    except repo.ProcedureError as err:
        error_class, message = _PROCEDURE_ERRORS.get(
            err.code, (Conflict, "Your order could not be created")
        )
        raise error_class(message) from None

    payment = charge_saved_card(card["gateway_token"])
    if not payment["approved"]:
        with db.transaction(db.CORE) as cur:
            repo.cancel_order(cur, order_id=order_id, user_id=principal.user_id)
        raise Conflict("The demo payment was declined. Your cart is unchanged")

    try:
        with db.transaction(db.SECURE) as scur:
            repo.record_payment(
                scur, order_id=order_id, card_id=card_id, amount=total,
                reference=payment["reference"],
            )
        with db.transaction(db.CORE) as cur:
            if not repo.mark_order_paid(cur, order_id):
                raise Conflict("The order could not be marked as paid")
    except Exception:
        # Best effort compensation: release reserved stock and void the demo payment.
        try:
            with db.transaction(db.CORE) as cur:
                repo.cancel_order(cur, order_id=order_id, user_id=principal.user_id)
        except Exception:
            logger.exception("Checkout compensation failed for order %s", order_id)
        try:
            with db.transaction(db.SECURE) as scur:
                repo.mark_payment_refunded(scur, order_id)
        except Exception:
            logger.exception("Checkout payment compensation failed for order %s", order_id)
        raise

    try:
        repo.clear_cart(principal.user_id, cart_items)
    except Exception:
        # The order is paid already; keep the success response and leave details for ops.
        logger.exception("Could not clear cart after checkout for order %s", order_id)

    return 200, {
        "order_id": order_id,
        "status": "paid",
        "total": total,
        "payment_status": "approved",
        "payment_reference": payment["reference"],
    }


lambda_handler = make_handler({"POST /checkout": checkout})
