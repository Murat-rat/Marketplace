"""Parameterised SQL for the buyer's order history.

The caller's user id always comes from the JWT. Core queries filter by that
user before any related rows or payment status are read.
"""

import pymysql


_SIGNAL_ERROR = 1644


class ProcedureError(Exception):
    """Business error signalled by sp_cancel_order."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def list_orders(cur, *, user_id: int, limit: int, offset: int) -> tuple[int, list[dict]]:
    cur.execute("SELECT COUNT(*) AS total FROM orders WHERE user_id = %s", (user_id,))
    total = cur.fetchone()["total"]
    cur.execute(
        """SELECT o.id, o.created_at, o.total, o.status,
                  (SELECT COUNT(*) FROM order_items oi WHERE oi.order_id = o.id) AS item_count
           FROM orders o
           WHERE o.user_id = %s
           ORDER BY o.created_at DESC, o.id DESC
           LIMIT %s OFFSET %s""",
        (user_id, limit, offset),
    )
    return total, cur.fetchall()


def get_order(cur, *, user_id: int, order_id: int) -> dict | None:
    cur.execute(
        """SELECT id, created_at, total, status, shipping_address
           FROM orders WHERE id = %s AND user_id = %s""",
        (order_id, user_id),
    )
    return cur.fetchone()


def list_order_items(cur, *, user_id: int, order_id: int) -> list[dict]:
    cur.execute(
        """SELECT oi.product_id, p.name, oi.quantity, oi.unit_price, oi.status,
                  (SELECT pi.url FROM product_images pi
                    WHERE pi.product_id = oi.product_id
                    ORDER BY pi.is_primary DESC, pi.sort_order ASC, pi.id ASC
                    LIMIT 1) AS image
           FROM order_items oi
           JOIN orders o ON o.id = oi.order_id
           JOIN products p ON p.id = oi.product_id
           WHERE oi.order_id = %s AND o.user_id = %s
           ORDER BY oi.id""",
        (order_id, user_id),
    )
    return cur.fetchall()


def list_shipments(cur, *, user_id: int, order_id: int) -> list[dict]:
    cur.execute(
        """SELECT sh.id, sh.status, sh.carrier, sh.tracking_number
           FROM shipments sh
           JOIN orders o ON o.id = sh.order_id
           WHERE sh.order_id = %s AND o.user_id = %s
           ORDER BY sh.id""",
        (order_id, user_id),
    )
    return cur.fetchall()


def get_payment_status(cur, order_id: int) -> str | None:
    cur.execute(
        "SELECT status FROM payments WHERE order_id = %s ORDER BY id DESC LIMIT 1",
        (order_id,),
    )
    row = cur.fetchone()
    return row["status"] if row else None


def cancel_order(cur, *, user_id: int, order_id: int) -> bool:
    """Cancel through the procedure and return whether the order had been paid."""
    try:
        cur.execute("CALL sp_cancel_order(%s, %s, @was_paid)", (order_id, user_id))
    except pymysql.err.MySQLError as err:
        if err.args and err.args[0] == _SIGNAL_ERROR:
            raise ProcedureError(str(err.args[1])) from None
        raise
    cur.execute("SELECT @was_paid AS was_paid")
    return bool(cur.fetchone()["was_paid"])


def refund_payment(cur, order_id: int) -> int:
    """Refund only an approved payment; return the number of rows changed."""
    cur.execute(
        "UPDATE payments SET status = 'refunded' WHERE order_id = %s AND status = 'approved'",
        (order_id,),
    )
    return cur.rowcount
