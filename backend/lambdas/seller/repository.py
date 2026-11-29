"""SQL for the seller Lambda (MySQL user app_seller, RDS #1).

Every query on products or images filters by the caller's seller_id, so a
product of another store behaves exactly like a missing one. Every value goes
through %s placeholders; the only SQL fragments chosen in code come from the
fixed _UPDATABLE whitelist, never from input.

app_seller may INSERT/UPDATE only the product columns below (migration 006):
it can never write average_rating, review_count or published_at.
"""

# Column -> SET fragment. The ONLY columns a seller may change.
_UPDATABLE = {
    "category_id": "category_id = %s",
    "name": "name = %s",
    "description": "description = %s",
    "price": "price = %s",
    "stock": "stock = %s",
    "is_active": "is_active = %s",
}

_PRODUCT_COLUMNS = """p.id, p.name, p.description, p.price, p.stock, p.is_active, p.category_id,
                      p.average_rating, p.review_count, p.published_at"""


# ---------------------------------------------------------------- checks

def seller_is_active(cur, seller_id: int) -> bool:
    cur.execute("SELECT is_active FROM sellers WHERE id = %s", (seller_id,))
    row = cur.fetchone()
    return bool(row and row["is_active"])


def category_is_valid(cur, category_id: int) -> bool:
    """Active subcategory whose parent is also active."""
    cur.execute(
        """SELECT c.id FROM categories c
           JOIN categories parent ON parent.id = c.parent_category_id
           WHERE c.id = %s AND c.is_active = TRUE AND parent.is_active = TRUE""",
        (category_id,),
    )
    return cur.fetchone() is not None


# ---------------------------------------------------------------- products

def search_products(cur, seller_id: int, *, like: str | None, limit: int, offset: int) -> tuple[int, list[dict]]:
    """Own products, including inactive and out-of-stock ones."""
    where = "p.seller_id = %s"
    params: tuple = (seller_id,)
    if like:
        where += " AND p.name LIKE %s ESCAPE '\\\\'"
        params += (like,)

    cur.execute(f"SELECT COUNT(*) AS total FROM products p WHERE {where}", params)
    total = cur.fetchone()["total"]
    cur.execute(
        f"SELECT {_PRODUCT_COLUMNS} FROM products p WHERE {where} "
        "ORDER BY p.published_at DESC, p.id DESC LIMIT %s OFFSET %s",
        params + (limit, offset),
    )
    return total, cur.fetchall()


def images_for_products(cur, seller_id: int, product_ids: list[int]) -> list[dict]:
    """Images of several own products in one query."""
    if not product_ids:
        return []
    placeholders = ", ".join(["%s"] * len(product_ids))  # only "%s" tokens, never values
    cur.execute(
        f"""SELECT pi.id, pi.product_id, pi.url, pi.is_primary, pi.sort_order
            FROM product_images pi
            JOIN products p ON p.id = pi.product_id
            WHERE p.seller_id = %s AND pi.product_id IN ({placeholders})
            ORDER BY pi.product_id, pi.is_primary DESC, pi.sort_order ASC, pi.id ASC""",
        (seller_id, *product_ids),
    )
    return cur.fetchall()


def get_product(cur, product_id: int, seller_id: int) -> dict | None:
    cur.execute(
        f"SELECT {_PRODUCT_COLUMNS} FROM products p WHERE p.id = %s AND p.seller_id = %s",
        (product_id, seller_id),
    )
    return cur.fetchone()


def insert_product(cur, seller_id: int, *, category_id: int, name: str, description: str | None,
                   price, stock: int) -> int:
    cur.execute(
        """INSERT INTO products (seller_id, category_id, name, description, price, stock, is_active)
           VALUES (%s, %s, %s, %s, %s, %s, TRUE)""",
        (seller_id, category_id, name, description, price, stock),
    )
    return cur.lastrowid


def update_product(cur, product_id: int, seller_id: int, changes: dict) -> None:
    unknown = set(changes) - set(_UPDATABLE)
    if unknown or not changes:
        raise ValueError("update_product: no columns or columns outside the whitelist")
    columns = [c for c in _UPDATABLE if c in changes]
    sql = (
        "UPDATE products SET "
        + ", ".join(_UPDATABLE[c] for c in columns)
        + " WHERE id = %s AND seller_id = %s"
    )
    cur.execute(sql, tuple(changes[c] for c in columns) + (product_id, seller_id))


# ---------------------------------------------------------------- images

def list_images(cur, product_id: int, seller_id: int, *, lock: bool = False) -> list[dict]:
    """Images of one own product. lock=True serialises concurrent uploads (count + insert)."""
    cur.execute(
        """SELECT pi.id, pi.url, pi.is_primary, pi.sort_order
           FROM product_images pi
           JOIN products p ON p.id = pi.product_id
           WHERE pi.product_id = %s AND p.seller_id = %s
           ORDER BY pi.is_primary DESC, pi.sort_order ASC, pi.id ASC"""
        + (" FOR UPDATE OF pi" if lock else ""),
        (product_id, seller_id),
    )
    return cur.fetchall()


def image_key_exists(cur, key: str) -> bool:
    cur.execute("SELECT id FROM product_images WHERE url = %s LIMIT 1", (key,))
    return cur.fetchone() is not None


def get_image(cur, image_id: int, product_id: int, seller_id: int) -> dict | None:
    cur.execute(
        """SELECT pi.id, pi.product_id, pi.url, pi.is_primary, pi.sort_order
           FROM product_images pi
           JOIN products p ON p.id = pi.product_id
           WHERE pi.id = %s AND pi.product_id = %s AND p.seller_id = %s""",
        (image_id, product_id, seller_id),
    )
    return cur.fetchone()


def insert_image(cur, product_id: int, key: str, *, is_primary: bool, sort_order: int) -> int:
    cur.execute(
        "INSERT INTO product_images (product_id, url, is_primary, sort_order) VALUES (%s, %s, %s, %s)",
        (product_id, key, is_primary, sort_order),
    )
    return cur.lastrowid


def set_primary(cur, product_id: int, image_id: int) -> None:
    """Call only after get_image() confirmed ownership in the same transaction."""
    cur.execute(
        "UPDATE product_images SET is_primary = FALSE WHERE product_id = %s AND id <> %s",
        (product_id, image_id),
    )
    cur.execute(
        "UPDATE product_images SET is_primary = TRUE WHERE product_id = %s AND id = %s",
        (product_id, image_id),
    )


def delete_image(cur, product_id: int, image_id: int) -> None:
    """Call only after get_image() confirmed ownership in the same transaction."""
    cur.execute("DELETE FROM product_images WHERE id = %s AND product_id = %s", (image_id, product_id))


def promote_first_image(cur, product_id: int) -> None:
    """Make the image with the lowest sort_order the primary one."""
    cur.execute(
        "UPDATE product_images SET is_primary = TRUE WHERE product_id = %s "
        "ORDER BY sort_order ASC, id ASC LIMIT 1",
        (product_id,),
    )
