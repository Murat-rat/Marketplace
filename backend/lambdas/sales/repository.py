"""SQL for the sales Lambda.

MySQL users:
    app_sales   (RDS #1): SELECT on orders, order_items, shipments, products
                          and EXECUTE on sp_update_shipment_status.
    app_sales_s (RDS #2): SELECT (id, order_id, status), UPDATE (status) on payments.

Every query filters by the caller's seller id (taken from the JWT), so a seller
can only ever see shipments that contain their own items. Shipments are created
by sp_place_order one per seller, so a shipment never mixes two sellers.
"""

import pymysql

# MySQL error raised by SIGNAL SQLSTATE '45000' inside the stored procedures.
_SIGNAL_ERROR = 1644

SHIPMENT_STATUSES = ("preparing", "shipped", "in_transit", "delivered", "returned")

# Unpaid orders are hidden: they may still be cancelled by a rejected payment.
_SELLER_SHIPMENTS = """
    FROM shipments sh
    JOIN orders o ON o.id = sh.order_id
    WHERE o.status <> 'pending'
      AND EXISTS (SELECT 1 FROM order_items oi
                   WHERE oi.shipment_id = sh.id AND oi.seller_id = %s)
      AND NOT EXISTS (SELECT 1 FROM order_items oi
                       WHERE oi.shipment_id = sh.id AND oi.seller_id <> %s)
"""


class ProcedureError(Exception):
    """A business error signalled by a stored procedure, e.g. SHIPMENT_NOT_FOUND."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def list_shipments(cur, *, seller_id: int, status: str | None, limit: int, offset: int) -> tuple[int, list[dict]]:
    where = _SELLER_SHIPMENTS
    params: tuple = (seller_id, seller_id)
    if status is not None:
        where += " AND sh.status = %s"
        params += (status,)

    cur.execute("SELECT COUNT(*) AS total " + where, params)
    total = cur.fetchone()["total"]

    cur.execute(
        """SELECT sh.id, sh.status, sh.carrier, sh.tracking_number, sh.shipped_at,
                  o.id AS order_id, o.created_at AS ordered_at, o.status AS order_status,
                  o.shipping_address
        """
        + where
        + " ORDER BY o.created_at DESC, sh.id DESC LIMIT %s OFFSET %s",
        params + (limit, offset),
    )
    return total, cur.fetchall()


def list_items(cur, *, seller_id: int, shipment_ids: list[int]) -> list[dict]:
    """Items of the given shipments that belong to the seller."""
    if not shipment_ids:
        return []
    placeholders = ", ".join(["%s"] * len(shipment_ids))  # only "%s" markers, never values
    cur.execute(
        f"""SELECT oi.shipment_id, oi.product_id, p.name, oi.quantity, oi.unit_price, oi.status
            FROM order_items oi
            JOIN products p ON p.id = oi.product_id
            WHERE oi.seller_id = %s AND oi.shipment_id IN ({placeholders})
            ORDER BY oi.id""",
        (seller_id, *shipment_ids),
    )
    return cur.fetchall()


def update_shipment_status(cur, *, seller_id: int, shipment_id: int, status: str,
                           carrier: str | None, tracking: str | None) -> str:
    """Run sp_update_shipment_status and return the order's new status.

    Raises ProcedureError with the procedure's code on a business error.
    """
    try:
        cur.execute(
            "CALL sp_update_shipment_status(%s, %s, %s, %s, %s, @order_status)",
            (seller_id, shipment_id, status, carrier, tracking),
        )
    except pymysql.err.MySQLError as err:
        if err.args and err.args[0] == _SIGNAL_ERROR:
            raise ProcedureError(str(err.args[1])) from None
        raise
    cur.execute("SELECT @order_status AS order_status")
    return cur.fetchone()["order_status"]


def get_order_id(cur, *, seller_id: int, shipment_id: int) -> int | None:
    cur.execute(
        """SELECT sh.order_id FROM shipments sh
           WHERE sh.id = %s
             AND EXISTS (SELECT 1 FROM order_items oi
                          WHERE oi.shipment_id = sh.id AND oi.seller_id = %s)""",
        (shipment_id, seller_id),
    )
    row = cur.fetchone()
    return row["order_id"] if row else None


def refund_order_payment(scur, order_id: int) -> int:
    """Mark the order's approved payment as refunded (RDS #2). Returns rows changed."""
    scur.execute(
        "UPDATE payments SET status = 'refunded' WHERE order_id = %s AND status = 'approved'",
        (order_id,),
    )
    return scur.rowcount
