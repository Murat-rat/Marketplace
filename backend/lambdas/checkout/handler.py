"""Checkout Lambda: buy everything in the caller's cart with a saved demo card.

POST /checkout  {address_id, card_id}

1. Per-user lock (MySQL GET_LOCK) so two simultaneous requests cannot buy the
   same cart twice.
2. Cart read from DynamoDB; card checked in RDS #2 (must be the caller's, active).
3. sp_place_order creates a 'pending' order, reserves stock, takes prices from
   the database. Nothing about prices or totals comes from the request.
4. Mock charge. Approved: payment 'approved', order 'paid', items 'confirmed',
   cart emptied (201). Declined: payment 'rejected', order cancelled through
   sp_cancel_order so the stock goes back, cart kept (402).
5. Any failure after the order exists cancels it, so stock is never left reserved.
"""

import logging

from common import db, validation
from common.auth_jwt import require_auth
from common.errors import AppError, Conflict, NotFound, ValidationError
from common.http import make_handler, parse_body
from common.mock_gateway import charge_saved_card

import repository as repo

logger = logging.getLogger()


class PaymentDeclined(AppError):
    status = 402
    code = "payment_declined"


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

    with db.transaction(db.CORE) as cur:
        locked = repo.acquire_checkout_lock(cur, principal.user_id)
    if not locked:
        raise Conflict("A checkout is already in progress for your account")
    try:
        return _checkout(principal.user_id, address_id, card_id)
    finally:
        try:
            with db.transaction(db.CORE) as cur:
                repo.release_checkout_lock(cur, principal.user_id)
        except Exception:
            # The lock also ends when the connection closes; never hide the real result.
            logger.warning("Could not release the checkout lock")


def _cancel_quietly(order_id: int, user_id: int) -> None:
    try:
        with db.transaction(db.CORE) as cur:
            repo.cancel_order(cur, order_id=order_id, user_id=user_id)
    except Exception:
        logger.exception("Checkout could not cancel order %s; its stock may stay reserved", order_id)


def _checkout(user_id: int, address_id: int, card_id: int):
    cart_items = repo.list_cart_items(user_id)
    if not cart_items:
        raise Conflict("Your cart is empty")
    items = [
        {"product_id": int(item["product_id"]), "quantity": int(item["quantity"])}
        for item in cart_items
    ]

    with db.transaction(db.SECURE) as scur:
        card = repo.get_active_card(scur, user_id=user_id, card_id=card_id)
    if card is None:
        raise NotFound("Choose one of your saved payment cards")

    try:
        # The stored procedure reserves stock and creates a pending order.
        with db.transaction(db.CORE) as cur:
            order_id, total = repo.place_order(cur, user_id=user_id, address_id=address_id, items=items)
    except repo.ProcedureError as err:
        error_class, message = _PROCEDURE_ERRORS.get(err.code, (Conflict, "Your order could not be created"))
        raise error_class(message) from None

    payment = charge_saved_card(card["gateway_token"], card["last4"])

    if not payment["approved"]:
        # Keep a record of the attempt, then give the stock back. The cart is kept.
        try:
            with db.transaction(db.SECURE) as scur:
                repo.record_payment(scur, order_id=order_id, card_id=card_id, amount=total,
                                    reference=payment["reference"], approved=False)
        except Exception:
            logger.exception("Could not record the declined payment of order %s", order_id)
        _cancel_quietly(order_id, user_id)
        raise PaymentDeclined("The demo payment was declined. Your cart is unchanged")

    try:
        with db.transaction(db.SECURE) as scur:
            repo.record_payment(scur, order_id=order_id, card_id=card_id, amount=total,
                                reference=payment["reference"], approved=True)
        with db.transaction(db.CORE) as cur:
            if not repo.mark_order_paid(cur, order_id):
                raise Conflict("The order could not be marked as paid")
    except Exception:
        # Release the reserved stock and void the demo payment, then report the error.
        _cancel_quietly(order_id, user_id)
        try:
            with db.transaction(db.SECURE) as scur:
                repo.mark_payment_refunded(scur, order_id)
        except Exception:
            logger.exception("Checkout payment compensation failed for order %s", order_id)
        raise

    try:
        repo.clear_cart(user_id, cart_items)
    except Exception:
        # The order is paid already; keep the success response and leave details for ops.
        logger.exception("Could not clear cart after checkout for order %s", order_id)

    return 201, {
        "order_id": order_id,
        "status": "paid",
        "total": total,
        "payment_status": "approved",
        "payment_reference": payment["reference"],
    }


lambda_handler = make_handler({"POST /checkout": checkout})
