"""DEVELOPMENT ONLY: in-memory API substitute for trying the desktop UI offline.

Enabled with LOCAL_DEMO=1. It accepts any email/password because there is no
server and no real data: it never contacts the API, AWS or a database, and
everything disappears when the app closes. It is not a way into real
accounts; the real login is always checked by the auth Lambda. The window
title says "Local demo" so this mode cannot be mistaken for the real app.
"""

from copy import deepcopy
from datetime import datetime
from decimal import Decimal

from api_client import ApiError
from api_client import MAX_IMAGE_BYTES, detect_image_type
from session import Session


_CATEGORIES = [
    {"id": 1, "parent_category_id": None, "name": "Electronics"},
    {"id": 2, "parent_category_id": 1, "name": "Phones"},
    {"id": 3, "parent_category_id": 1, "name": "Laptops"},
    {"id": 4, "parent_category_id": None, "name": "Home"},
    {"id": 5, "parent_category_id": 4, "name": "Kitchen"},
    {"id": 6, "parent_category_id": None, "name": "Books"},
    {"id": 7, "parent_category_id": 6, "name": "Programming"},
    {"id": 8, "parent_category_id": None, "name": "Sports"},
    {"id": 9, "parent_category_id": 8, "name": "Fitness"},
]

_PRODUCTS = [
    {"id": 1, "name": "Nova X5 Smartphone", "description": "128 GB storage and a dual camera.",
     "price": "6499.00", "stock": 12, "average_rating": "4.6", "review_count": 18,
     "category_id": 2, "store_name": "Demo Store"},
    {"id": 2, "name": "Nova Lite Smartphone", "description": "An affordable phone with a long-lasting battery.",
     "price": "3299.00", "stock": 0, "average_rating": "4.1", "review_count": 9,
     "category_id": 2, "store_name": "Demo Store"},
    {"id": 3, "name": "AirBook 14 Laptop", "description": "16 GB RAM and a 512 GB SSD.",
     "price": "15999.00", "stock": 5, "average_rating": "4.8", "review_count": 11,
     "category_id": 3, "store_name": "Demo Store"},
    {"id": 4, "name": "Wireless Headphones", "description": "Noise cancelling with 30 hours of battery.",
     "price": "2199.00", "stock": 20, "average_rating": "4.4", "review_count": 23,
     "category_id": 1, "store_name": "Audio House"},
    {"id": 5, "name": "Coffee Maker", "description": "Programmable 12-cup coffee maker.",
     "price": "1299.00", "stock": 8, "average_rating": "4.2", "review_count": 7,
     "category_id": 5, "store_name": "Home Shop"},
    {"id": 6, "name": "Python for Beginners", "description": "A friendly introduction to programming.",
     "price": "459.00", "stock": 25, "average_rating": "4.9", "review_count": 31,
     "category_id": 7, "store_name": "Book Corner"},
    {"id": 7, "name": "Adjustable Dumbbell Pair", "description": "Quick-change weights for home workouts.",
     "price": "4299.00", "stock": 3, "average_rating": "4.5", "review_count": 12,
     "category_id": 9, "store_name": "Active Life"},
]


class LocalDemoApi:
    """Implements the desktop API methods without network or persistent storage."""

    def __init__(self, session: Session):
        self.session = session
        self._next_user_id = 1
        self._next_order_id = 1
        self._users_by_email: dict[str, dict] = {}
        self._carts: dict[int, dict[int, int]] = {}
        self._profiles: dict[int, dict] = {}
        self._addresses: dict[int, list[dict]] = {}
        self._cards: dict[int, list[dict]] = {}
        self._orders: dict[int, list[dict]] = {}
        self._sales: dict[int, list[dict]] = {}
        self._reviews: dict[int, dict[int, dict]] = {}
        self._seller_products: dict[int, list[dict]] = {}
        self._next_seller_ids = {"product": 1000, "image": 1}

    def login(self, email: str, password: str) -> None:
        user = self._users_by_email.get(email.lower())
        if user is None:
            name = email.split("@", 1)[0].replace(".", " ").title() or "Demo User"
            user = self._make_user(name, email, None)
        self.session.start("local-demo-token", 3600, user)

    def register(self, *, name: str, email: str, password: str, account_type: str,
                 phone: str | None = None, store_name: str | None = None,
                 store_description: str | None = None) -> None:
        seller_id = self._next_user_id if account_type == "seller" else None
        user = self._make_user(name, email, seller_id, phone=phone, store_name=store_name)
        self.session.start("local-demo-token", 3600, user)

    def logout(self) -> None:
        self.session.clear()

    def get_categories(self) -> list[dict]:
        self._require_session()
        return [dict(category) for category in _CATEGORIES]

    def search_products(self, *, q: str = "", category_id: int | None = None, sort: str = "newest",
                        in_stock: bool = False, page: int = 1, page_size: int = 20) -> dict:
        self._require_session()
        products = [product for product in _PRODUCTS if q.strip().lower() in
                    f"{product['name']} {product['description']}".lower()]
        if category_id is not None:
            category_ids = {category_id}
            changed = True
            while changed:
                changed = False
                for category in _CATEGORIES:
                    if category["parent_category_id"] in category_ids and category["id"] not in category_ids:
                        category_ids.add(category["id"])
                        changed = True
            products = [product for product in products if product["category_id"] in category_ids]
        if in_stock:
            products = [product for product in products if product["stock"] > 0]

        if sort == "price_asc":
            products.sort(key=lambda product: (Decimal(product["price"]), product["id"]))
        elif sort == "price_desc":
            products.sort(key=lambda product: (-Decimal(product["price"]), -product["id"]))
        elif sort == "rating":
            products.sort(key=lambda product: (-Decimal(product["average_rating"]),
                                               -product["review_count"], -product["id"]))
        else:
            products.sort(key=lambda product: product["id"], reverse=True)

        total = len(products)
        pages = max(1, (total + page_size - 1) // page_size)
        start = (page - 1) * page_size
        items = [self._summary(product) for product in products[start:start + page_size]]
        return {"items": items, "page": page, "page_size": page_size,
                "total": total, "pages": pages}

    def get_product(self, product_id: int) -> dict:
        self._require_session()
        product = self._find_product(product_id)
        if product is None:
            raise ApiError(404, "not_found", "This product does not exist or is no longer available")
        category_path = []
        category_id = product["category_id"]
        while category_id is not None:
            category = next((item for item in _CATEGORIES if item["id"] == category_id), None)
            if category is None:
                break
            category_path.append({"id": category["id"], "name": category["name"]})
            category_id = category["parent_category_id"]
        category_path.reverse()
        rating = self._demo_rating(product_id) if self._product_reviews(product_id) else {}
        return {
            **self._summary(product),
            **rating,
            "description": product["description"],
            "published_at": None,
            "category_path": category_path,
            "seller": {"id": 1, "store_name": product["store_name"], "description": "Demo seller"},
            "images": [],
        }

    def get_cart(self) -> dict:
        user_id = self._require_session()
        cart = self._carts.setdefault(user_id, {})
        items = []
        subtotal = Decimal("0.00")
        total_quantity = 0
        for product_id, quantity in sorted(cart.items()):
            product = self._find_product(product_id)
            if product is None:
                continue
            price = Decimal(product["price"])
            line_total = price * quantity
            subtotal += line_total
            total_quantity += quantity
            items.append({
                "product_id": product_id,
                "name": product["name"],
                "unit_price": str(price),
                "quantity": quantity,
                "stock": product["stock"],
                "available": product["stock"] > 0 and quantity <= product["stock"],
                "line_total": str(line_total),
            })
        return {"items": items, "subtotal": str(subtotal),
                "total_quantity": total_quantity, "item_count": len(items)}

    def add_to_cart(self, product_id: int) -> dict:
        user_id = self._require_session()
        product = self._find_product(product_id)
        if product is None:
            raise ApiError(404, "not_found", "Product not found")
        cart = self._carts.setdefault(user_id, {})
        quantity = cart.get(product_id, 0)
        if product["stock"] <= quantity:
            raise ApiError(409, "conflict", "You cannot add more than the available stock")
        cart[product_id] = quantity + 1
        return {"product_id": product_id, "quantity": quantity + 1}

    def set_cart_quantity(self, product_id: int, quantity: int) -> dict:
        user_id = self._require_session()
        cart = self._carts.setdefault(user_id, {})
        if quantity <= 0:
            cart.pop(product_id, None)
            return {"product_id": product_id, "quantity": 0}
        product = self._find_product(product_id)
        if product is None or product_id not in cart:
            raise ApiError(404, "not_found", "This product is not in your cart")
        if quantity > product["stock"]:
            raise ApiError(409, "conflict", "The requested quantity exceeds available stock")
        cart[product_id] = quantity
        return {"product_id": product_id, "quantity": quantity}

    def remove_cart_item(self, product_id: int) -> dict:
        user_id = self._require_session()
        self._carts.setdefault(user_id, {}).pop(product_id, None)
        return {"product_id": product_id, "removed": True}

    def checkout(self, address_id: int, card_id: int) -> dict:
        user_id = self._require_session()
        address = next((row for row in self._addresses[user_id] if row["id"] == int(address_id)), None)
        card = next((row for row in self._cards[user_id] if row["id"] == int(card_id)), None)
        if address is None:
            raise ApiError(404, "not_found", "Choose one of your saved addresses")
        if card is None:
            raise ApiError(404, "not_found", "Choose one of your saved payment cards")
        cart = self._carts.setdefault(user_id, {})
        if not cart:
            raise ApiError(409, "conflict", "Your cart is empty")
        subtotal = Decimal("0.00")
        products = []
        for product_id, quantity in cart.items():
            product = self._find_product(product_id)
            if product is None or product["stock"] < quantity:
                raise ApiError(409, "conflict", "A product in your cart is no longer available")
            subtotal += Decimal(str(product["price"])) * quantity
            products.append((product, quantity))
        order_items = [
            {
                "product_id": product["id"], "name": product["name"],
                "quantity": quantity, "unit_price": str(product["price"]),
                "status": "confirmed", "image_url": None,
            }
            for product, quantity in products
        ]
        for product, quantity in products:
            product["stock"] -= quantity
        order_id = self._next_order_id
        self._next_order_id += 1
        shipment = {
            "id": order_id, "status": "preparing", "carrier": None,
            "tracking_number": None,
        }
        shipping_address = ", ".join(
            (address["address_line"], address["city"], address["postal_code"])
        )
        self._orders[user_id].append({
            "id": order_id,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "total": str(subtotal),
            "status": "paid",
            "shipping_address": shipping_address,
            "items": order_items,
            "shipments": [shipment],
            "payment_status": "approved",
        })
        cart.clear()
        return {"order_id": order_id, "status": "paid", "total": str(subtotal),
                "payment_status": "approved", "payment_reference": f"local-demo-{order_id}"}

    # ------------------------------------------------------------ account

    def get_account(self) -> dict:
        return dict(self._profiles[self._require_session()])

    def update_account(self, **changes) -> dict:
        profile = self._profiles[self._require_session()]
        profile.update(changes)
        return dict(profile)

    def get_addresses(self) -> list[dict]:
        return [dict(row) for row in self._addresses[self._require_session()]]

    def add_address(self, **address) -> dict:
        user_id = self._require_session()
        rows = self._addresses[user_id]
        if len(rows) >= 10:
            raise ApiError(409, "conflict", "You can save up to 10 addresses")
        if address.get("is_default"):
            for row in rows:
                row["is_default"] = False
        row = {"id": max((item["id"] for item in rows), default=0) + 1, **address}
        row.setdefault("label", None)
        row.setdefault("is_default", False)
        rows.append(row)
        return dict(row)

    def update_address(self, address_id: int, **changes) -> dict:
        rows = self._addresses[self._require_session()]
        row = next((item for item in rows if item["id"] == int(address_id)), None)
        if row is None:
            raise ApiError(404, "not_found", "Address not found")
        if changes.get("is_default"):
            for item in rows:
                item["is_default"] = False
        row.update(changes)
        return dict(row)

    def delete_address(self, address_id: int) -> dict:
        rows = self._addresses[self._require_session()]
        before = len(rows)
        rows[:] = [row for row in rows if row["id"] != int(address_id)]
        if len(rows) == before:
            raise ApiError(404, "not_found", "Address not found")
        return {"id": int(address_id), "removed": True}

    def get_cards(self) -> list[dict]:
        return [dict(row) for row in self._cards[self._require_session()]]

    def add_card(self, *, holder_name: str, number: str, expiry: str, cvv: str) -> dict:
        rows = self._cards[self._require_session()]
        if len(rows) >= 5:
            raise ApiError(409, "conflict", "You can save up to 5 active cards")
        if number.startswith("4"):
            brand = "Visa"
        elif len(number) >= 2 and 51 <= int(number[:2]) <= 55:
            brand = "Mastercard"
        elif number.startswith(("34", "37")):
            brand = "Amex"
        else:
            brand = "Card"
        row = {"id": max((item["id"] for item in rows), default=0) + 1,
               "holder_name": holder_name, "brand": brand,
               "last4": number[-4:], "expiry": expiry}
        rows.append(row)
        return dict(row)

    def delete_card(self, card_id: int) -> dict:
        rows = self._cards[self._require_session()]
        before = len(rows)
        rows[:] = [row for row in rows if row["id"] != int(card_id)]
        if len(rows) == before:
            raise ApiError(404, "not_found", "Card not found")
        return {"id": int(card_id), "removed": True}

    # ------------------------------------------------------------ orders

    def get_orders(self, *, page: int = 1) -> dict:
        user_id = self._require_session()
        page_size = 20
        rows = sorted(self._orders[user_id], key=lambda row: row["id"], reverse=True)
        total = len(rows)
        start = (int(page) - 1) * page_size
        summaries = [
            {
                "id": row["id"], "created_at": row["created_at"],
                "total": row["total"], "status": row["status"],
                "item_count": len(row["items"]),
            }
            for row in rows[start:start + page_size]
        ]
        return {
            "orders": summaries, "page": int(page), "page_size": page_size,
            "total": total, "pages": max(1, -(-total // page_size)),
        }

    def get_order(self, order_id: int) -> dict:
        user_id = self._require_session()
        order = next((row for row in self._orders[user_id] if row["id"] == int(order_id)), None)
        if order is None:
            raise ApiError(404, "not_found", "This order does not exist")
        return deepcopy(order)

    def cancel_order(self, order_id: int) -> dict:
        user_id = self._require_session()
        order = next((row for row in self._orders[user_id] if row["id"] == int(order_id)), None)
        if order is None:
            raise ApiError(404, "not_found", "This order does not exist")
        if order["status"] not in {"pending", "paid"} or any(
            shipment["status"] != "preparing" for shipment in order["shipments"]
        ):
            raise ApiError(409, "conflict", "This order can no longer be cancelled")
        for item in order["items"]:
            product = self._find_product(item["product_id"])
            if product is not None:
                product["stock"] += item["quantity"]
            item["status"] = "cancelled"
        was_paid = order["status"] == "paid"
        order["status"] = "cancelled"
        order["shipments"] = []
        if was_paid:
            order["payment_status"] = "refunded"
        return {"order_id": int(order_id), "status": "cancelled", "refunded": was_paid}

    # ------------------------------------------------------------ sales (sellers)

    _DEMO_MOVES = {
        "preparing": {"shipped"},
        "shipped": {"in_transit", "delivered", "returned"},
        "in_transit": {"delivered", "returned"},
    }

    def get_sales(self, *, status: str | None = None, page: int = 1) -> dict:
        shipments = self._seller_shipments()
        if status:
            shipments = [s for s in shipments if s["status"] == status]
        page_size = 20
        total = len(shipments)
        start = (page - 1) * page_size
        return {"shipments": [dict(s) for s in shipments[start:start + page_size]], "page": page,
                "page_size": page_size, "total": total, "pages": max(1, -(-total // page_size))}

    def update_shipment_status(self, shipment_id: int, status: str, *,
                               carrier: str | None = None, tracking: str | None = None) -> dict:
        shipment = next((s for s in self._seller_shipments() if s["id"] == int(shipment_id)), None)
        if shipment is None:
            raise ApiError(404, "not_found", "This shipment does not exist")
        if status not in self._DEMO_MOVES.get(shipment["status"], set()):
            raise ApiError(409, "conflict", "This shipment cannot move to that status")
        if status == "shipped":
            if not (carrier or "").strip() or not (tracking or "").strip():
                raise ApiError(400, "validation_error", "Carrier and tracking number are required to ship")
            shipment["carrier"], shipment["tracking_number"] = carrier.strip(), tracking.strip()
        shipment["status"] = status
        shipment["order_status"] = {"delivered": "delivered", "returned": "cancelled"}.get(status, "shipped")
        refunded = status == "returned"
        return {"shipment_id": shipment["id"], "status": status,
                "order_status": shipment["order_status"], "refunded": refunded}

    def _seller_shipments(self) -> list[dict]:
        user_id = self._require_session()
        if self.session.user.seller_id is None:
            raise ApiError(403, "forbidden", "Only sellers can do this")
        if user_id not in self._sales:
            p1, p2, p3 = (self._find_product(i) for i in (1, 4, 6))
            self._sales[user_id] = [
                self._demo_shipment(101, 5001, "2026-11-25T10:30:00", "preparing", "paid",
                                    "Av. Morelos 120, Cuernavaca, 62000", [(p1, 1), (p2, 2)]),
                self._demo_shipment(102, 5002, "2026-11-22T16:05:00", "shipped", "shipped",
                                    "Calle Juarez 45, Puebla, 72000", [(p3, 3)], "DHL", "1Z999AA10123456784"),
                self._demo_shipment(103, 5003, "2026-11-18T09:12:00", "delivered", "delivered",
                                    "Insurgentes Sur 300, CDMX, 03100", [(p2, 1)], "Estafeta", "EST123456"),
            ]
        return self._sales[user_id]

    @staticmethod
    def _demo_shipment(shipment_id, order_id, ordered_at, status, order_status, address, lines,
                       carrier=None, tracking=None) -> dict:
        items = []
        for product, quantity in lines:
            price = Decimal(product["price"])
            items.append({"product_id": product["id"], "name": product["name"], "quantity": quantity,
                          "unit_price": str(price), "line_total": str(price * quantity), "status": "confirmed"})
        return {"id": shipment_id, "status": status, "carrier": carrier, "tracking_number": tracking,
                "shipped_at": None, "order_id": order_id, "ordered_at": ordered_at,
                "order_status": order_status, "shipping_address": address, "items": items,
                "total": str(sum(Decimal(i["line_total"]) for i in items))}

    # ------------------------------------------------------------ reviews

    # Products the demo user pretends to have received, so the review form can be tried.
    _DEMO_DELIVERED = {1, 4, 6}

    def get_reviews(self, product_id: int, *, page: int = 1) -> dict:
        user_id = self._require_session()
        if self._find_product(product_id) is None:
            raise ApiError(404, "not_found", "This product does not exist or is no longer available")
        reviews = sorted(self._product_reviews(product_id).items(),
                         key=lambda pair: pair[1]["publication_date"], reverse=True)
        page_size = 10
        start = (page - 1) * page_size
        mine = self._product_reviews(product_id).get(user_id)
        return {
            "reviews": [{"rating": r["rating"], "comment": r["comment"], "publication_date": r["publication_date"],
                         "author": r["author"], "is_mine": uid == user_id}
                        for uid, r in reviews[start:start + page_size]],
            "my_review": {"rating": mine["rating"], "comment": mine["comment"]} if mine else None,
            "can_review": int(product_id) in self._DEMO_DELIVERED,
            "page": page, "page_size": page_size, "total": len(reviews),
            "pages": max(1, -(-len(reviews) // page_size)),
        }

    def save_review(self, product_id: int, rating: int, comment: str | None = None) -> dict:
        user_id = self._require_session()
        if int(product_id) not in self._DEMO_DELIVERED:
            raise ApiError(403, "forbidden", "You can review a product only after it has been delivered to you")
        if not 1 <= int(rating) <= 5:
            raise ApiError(400, "validation_error", "'rating' must be between 1 and 5")
        self._product_reviews(product_id)[user_id] = {
            "rating": int(rating), "comment": comment or "", "publication_date": "2026-11-28T12:00:00+00:00",
            "author": self.session.user.name.split(" ")[0] or "Customer",
        }
        return {"rating": int(rating), "comment": comment or "", **self._demo_rating(product_id)}

    def delete_review(self, product_id: int) -> dict:
        user_id = self._require_session()
        if self._product_reviews(product_id).pop(user_id, None) is None:
            raise ApiError(404, "not_found", "You have not reviewed this product")
        return {"deleted": True, **self._demo_rating(product_id)}

    def _product_reviews(self, product_id: int) -> dict[int, dict]:
        if int(product_id) not in self._reviews:
            seeded = {}
            if int(product_id) in (1, 4):
                seeded = {
                    -1: {"rating": 5, "comment": "Arrived quickly and works great.",
                         "publication_date": "2026-11-10T09:00:00+00:00", "author": "Lucia"},
                    -2: {"rating": 4, "comment": "Good value for the price.",
                         "publication_date": "2026-11-15T18:30:00+00:00", "author": "Marco"},
                }
            self._reviews[int(product_id)] = seeded
        return self._reviews[int(product_id)]

    def _demo_rating(self, product_id: int) -> dict:
        ratings = [r["rating"] for r in self._product_reviews(product_id).values()]
        if not ratings:
            return {"average_rating": "0.0", "review_count": 0}
        average = (Decimal(sum(ratings)) / len(ratings)).quantize(Decimal("0.1"))
        return {"average_rating": str(average), "review_count": len(ratings)}

    # ------------------------------------------------------------ seller products

    _SELLER_FIELDS = {"category_id", "name", "description", "price", "stock", "is_active"}

    def get_seller_products(self, page: int = 1, q: str = "") -> dict:
        products = self._own_products()
        if q.strip():
            products = [p for p in products if q.strip().lower() in p["name"].lower()]
        products = sorted(products, key=lambda p: p["id"], reverse=True)
        page_size = 20
        start = (int(page) - 1) * page_size
        return {"items": [self._seller_view(p) for p in products[start:start + page_size]],
                "page": int(page), "page_size": page_size, "total": len(products),
                "pages": max(1, -(-len(products) // page_size))}

    def create_seller_product(self, *, category_id: int, name: str, price, stock: int,
                              description: str | None = None) -> dict:
        products = self._own_products()
        values = self._check_product_values({"category_id": category_id, "name": name, "price": price,
                                             "stock": stock, "description": description})
        self._next_seller_ids["product"] += 1
        product = {"id": self._next_seller_ids["product"], "is_active": True, "images": [], **values}
        products.append(product)
        return self._seller_view(product)

    def update_seller_product(self, product_id: int, changes: dict) -> dict:
        product = self._own_product(product_id)
        unknown = set(changes) - self._SELLER_FIELDS
        if unknown or not changes:
            raise ApiError(400, "validation_error", "There is nothing valid to change.")
        values = self._check_product_values(changes)
        if "is_active" in changes:
            if not isinstance(changes["is_active"], bool):
                raise ApiError(400, "validation_error", "'is_active' must be true or false", "is_active")
            values["is_active"] = changes["is_active"]
        product.update(values)
        return self._seller_view(product)

    def add_product_image(self, product_id: int, data: bytes) -> dict:
        product = self._own_product(product_id)
        if not isinstance(data, (bytes, bytearray)) or not 0 < len(data) <= MAX_IMAGE_BYTES:
            raise ApiError(400, "validation_error", "The photo must be between 1 byte and 5 MB.")
        if detect_image_type(data) is None:
            raise ApiError(400, "validation_error", "Only JPEG, PNG or WebP photos are accepted.")
        images = product["images"]
        if len(images) >= 5:
            raise ApiError(409, "conflict", "A product can have at most 5 photos")
        image = {"id": self._next_seller_ids["image"], "url": None, "is_primary": not images,
                 "sort_order": max((i["sort_order"] for i in images), default=-1) + 1}
        self._next_seller_ids["image"] += 1
        images.append(image)  # the demo keeps only a record: no file is stored anywhere
        return dict(image)

    def set_primary_image(self, product_id: int, image_id: int) -> dict:
        image = self._own_image(product_id, image_id)
        for other in self._own_product(product_id)["images"]:
            other["is_primary"] = other is image
        return dict(image)

    def delete_product_image(self, product_id: int, image_id: int) -> dict:
        image = self._own_image(product_id, image_id)
        images = self._own_product(product_id)["images"]
        images.remove(image)
        if image["is_primary"] and images:
            min(images, key=lambda i: (i["sort_order"], i["id"]))["is_primary"] = True
        return {"id": int(image_id), "deleted": True}

    def _own_products(self) -> list[dict]:
        self._require_session()
        seller_id = self.session.user.seller_id
        if seller_id is None:
            raise ApiError(403, "forbidden", "Only sellers can do this")
        return self._seller_products.setdefault(seller_id, [])

    def _own_product(self, product_id: int) -> dict:
        product = next((p for p in self._own_products() if p["id"] == int(product_id)), None)
        if product is None:
            raise ApiError(404, "not_found", "This product does not exist")
        return product

    def _own_image(self, product_id: int, image_id: int) -> dict:
        image = next((i for i in self._own_product(product_id)["images"] if i["id"] == int(image_id)), None)
        if image is None:
            raise ApiError(404, "not_found", "This photo does not exist")
        return image

    @staticmethod
    def _check_product_values(values: dict) -> dict:
        """Basic version of the seller Lambda's checks (the real ones run on the server)."""
        out = {}
        if "category_id" in values:
            category = next((c for c in _CATEGORIES if c["id"] == values["category_id"]), None)
            if category is None or category["parent_category_id"] is None:
                raise ApiError(400, "validation_error", "'category_id' must be an active subcategory", "category_id")
            out["category_id"] = category["id"]
        if "name" in values:
            name = values["name"].strip() if isinstance(values["name"], str) else ""
            if not name or len(name) > 120:
                raise ApiError(400, "validation_error", "'name' must be between 1 and 120 characters", "name")
            out["name"] = name
        if "description" in values:
            description = (values["description"] or "").strip()
            if len(description) > 5000:
                raise ApiError(400, "validation_error", "'description' is too long", "description")
            out["description"] = description or None
        if "price" in values:
            try:
                price = Decimal(str(values["price"]))
            except ArithmeticError:
                price = Decimal("0")
            if not price.is_finite() or price <= 0 or price > Decimal("99999999.99") or price.as_tuple().exponent < -2:
                raise ApiError(400, "validation_error",
                               "'price' must be a positive amount with at most 2 decimals", "price")
            out["price"] = str(price.quantize(Decimal("0.01")))
        if "stock" in values:
            stock = values["stock"]
            if isinstance(stock, bool) or not isinstance(stock, int) or not 0 <= stock <= 100000:
                raise ApiError(400, "validation_error", "'stock' must be between 0 and 100000", "stock")
            out["stock"] = stock
        return out

    @staticmethod
    def _seller_view(product: dict) -> dict:
        images = sorted(product["images"], key=lambda i: (not i["is_primary"], i["sort_order"], i["id"]))
        return {
            "id": product["id"], "name": product["name"], "description": product.get("description") or "",
            "price": product["price"], "stock": product["stock"], "available": product["stock"] > 0,
            "is_active": product["is_active"], "category_id": product["category_id"],
            "average_rating": "0.0", "review_count": 0, "published_at": None,
            "images": [dict(i) for i in images],
        }

    def _require_session(self) -> int:
        if not self.session.active or self.session.user is None:
            raise ApiError(401, "unauthorized", "Your session has expired. Please sign in again.")
        return self.session.user.id

    def _make_user(self, name: str, email: str, seller_id: int | None,
                   *, phone: str | None = None, store_name: str | None = None) -> dict:
        user = {"id": self._next_user_id, "name": name, "email": email.lower(),
                "role": "buyer", "seller_id": seller_id}
        self._next_user_id += 1
        self._users_by_email[user["email"]] = user
        self._profiles[user["id"]] = {
            "name": name,
            "email": email.lower(),
            "phone": phone,
            "seller": {"store_name": store_name or "Demo Store"} if seller_id else None,
        }
        self._addresses[user["id"]] = []
        self._cards[user["id"]] = []
        self._orders[user["id"]] = []
        return user

    @staticmethod
    def _find_product(product_id: int) -> dict | None:
        return next((product for product in _PRODUCTS if product["id"] == int(product_id)), None)

    @staticmethod
    def _summary(product: dict) -> dict:
        return {
            "id": product["id"],
            "name": product["name"],
            "price": product["price"],
            "available": product["stock"] > 0,
            "stock": product["stock"],
            "average_rating": product["average_rating"],
            "review_count": product["review_count"],
            "category_id": product["category_id"],
            "seller": {"id": 1, "store_name": product["store_name"]},
            "image_url": None,
        }
