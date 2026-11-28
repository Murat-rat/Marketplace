"""Parameterised SQL for the account Lambda."""

_ADDRESS_COLUMNS = {
    "label": "label",
    "address_line": "address_line",
    "city": "city",
    "postal_code": "postal_code",
    "is_default": "is_default",
}


# ---------- profile (RDS #1) ----------

def get_profile(cur, user_id: int) -> dict | None:
    cur.execute(
        "SELECT u.name, u.email, u.phone, s.store_name "
        "FROM users u LEFT JOIN sellers s ON s.user_id = u.id "
        "WHERE u.id = %s",
        (user_id,),
    )
    return cur.fetchone()


def update_profile(cur, user_id: int, *, name=..., phone=...) -> None:
    if name is not ... and phone is not ...:
        cur.execute("UPDATE users SET name = %s, phone = %s WHERE id = %s", (name, phone, user_id))
    elif name is not ...:
        cur.execute("UPDATE users SET name = %s WHERE id = %s", (name, user_id))
    else:
        cur.execute("UPDATE users SET phone = %s WHERE id = %s", (phone, user_id))


# ---------- addresses (RDS #1) ----------

def list_addresses(cur, user_id: int) -> list[dict]:
    cur.execute(
        "SELECT id, label, address_line, city, postal_code, is_default "
        "FROM addresses WHERE user_id = %s ORDER BY is_default DESC, id ASC",
        (user_id,),
    )
    return cur.fetchall()


def get_address(cur, user_id: int, address_id: int) -> dict | None:
    cur.execute(
        "SELECT id, label, address_line, city, postal_code, is_default "
        "FROM addresses WHERE id = %s AND user_id = %s",
        (address_id, user_id),
    )
    return cur.fetchone()


def lock_addresses(cur, user_id: int) -> int:
    cur.execute("SELECT id FROM addresses WHERE user_id = %s FOR UPDATE", (user_id,))
    return len(cur.fetchall())


def clear_default_addresses(cur, user_id: int) -> None:
    cur.execute("UPDATE addresses SET is_default = FALSE WHERE user_id = %s AND is_default = TRUE", (user_id,))


def insert_address(cur, user_id: int, *, label, address_line: str, city: str,
                   postal_code: str, is_default: bool) -> int:
    cur.execute(
        "INSERT INTO addresses (user_id, label, address_line, city, postal_code, is_default) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (user_id, label, address_line, city, postal_code, is_default),
    )
    return cur.lastrowid


def update_address(cur, user_id: int, address_id: int, changes: dict) -> None:
    assignments = ", ".join(f"{_ADDRESS_COLUMNS[key]} = %s" for key in changes)
    params = tuple(changes.values()) + (address_id, user_id)
    cur.execute(f"UPDATE addresses SET {assignments} WHERE id = %s AND user_id = %s", params)


def delete_address(cur, user_id: int, address_id: int) -> bool:
    cur.execute("DELETE FROM addresses WHERE id = %s AND user_id = %s", (address_id, user_id))
    return cur.rowcount == 1


# ---------- cards (RDS #2) ----------

def list_cards(cur, user_id: int) -> list[dict]:
    cur.execute(
        "SELECT id, holder_name, brand, last4, expiry FROM cards "
        "WHERE user_id = %s AND is_active = TRUE ORDER BY id DESC",
        (user_id,),
    )
    return cur.fetchall()


def lock_active_cards(cur, user_id: int) -> int:
    cur.execute("SELECT id FROM cards WHERE user_id = %s AND is_active = TRUE FOR UPDATE", (user_id,))
    return len(cur.fetchall())


def insert_card(cur, user_id: int, *, holder_name: str, token: str, last4: str,
                brand: str, expiry: str) -> int:
    cur.execute(
        "INSERT INTO cards (user_id, holder_name, last4, brand, gateway_token, expiry, is_active) "
        "VALUES (%s, %s, %s, %s, %s, %s, TRUE)",
        (user_id, holder_name, last4, brand, token, expiry),
    )
    return cur.lastrowid


def get_card(cur, user_id: int, card_id: int) -> dict | None:
    cur.execute(
        "SELECT id, holder_name, brand, last4, expiry FROM cards "
        "WHERE id = %s AND user_id = %s AND is_active = TRUE",
        (card_id, user_id),
    )
    return cur.fetchone()


def deactivate_card(cur, user_id: int, card_id: int) -> bool:
    cur.execute(
        "UPDATE cards SET is_active = FALSE WHERE id = %s AND user_id = %s AND is_active = TRUE",
        (card_id, user_id),
    )
    return cur.rowcount == 1
