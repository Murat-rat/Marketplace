"""The only place the desktop app talks to the backend.

Every call returns parsed JSON or raises ApiError with a message that is
safe to show to the user.
"""

import requests

from session import Session

TIMEOUT_SECONDS = 20
MAX_IMAGE_BYTES = 5 * 1024 * 1024

# Photo formats a seller may upload: content type -> test on the first bytes
# (same rules the seller Lambda applies after the upload).
_IMAGE_SIGNATURES = {
    "image/jpeg": lambda b: b[:3] == b"\xff\xd8\xff",
    "image/png": lambda b: b[:8] == b"\x89PNG\r\n\x1a\n",
    "image/webp": lambda b: b[:4] == b"RIFF" and b[8:12] == b"WEBP",
}
_SELLER_PRODUCT_FIELDS = ("category_id", "name", "description", "price", "stock", "is_active")


def detect_image_type(data: bytes) -> str | None:
    """Content type of a JPEG/PNG/WebP file judged by its content, or None."""
    head = bytes(data[:16])
    return next((ct for ct, looks_right in _IMAGE_SIGNATURES.items() if looks_right(head)), None)


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, field: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.field = field

    @property
    def session_expired(self) -> bool:
        return self.status == 401 and self.code == "unauthorized"


class ApiClient:
    def __init__(self, base_url: str, session: Session):
        self.base_url = base_url
        self.session = session
        self._http = requests.Session()
        self._http.headers.update({"Accept": "application/json", "User-Agent": "MarketplaceDesktop/0.1"})
        # Images come from S3, not from our API: a separate session that
        # never carries the login token.
        self._images = requests.Session()

    # ------------------------------------------------------------ core

    def _request(self, method: str, path: str, body: dict | None = None, auth: bool = True,
                 params: dict | None = None) -> dict:
        headers = {}
        if auth:
            token = self.session.token
            if token is None:
                raise ApiError(401, "unauthorized", "Your session has expired. Please sign in again.")
            headers["Authorization"] = f"Bearer {token}"
        try:
            resp = self._http.request(
                method, self.base_url + path, json=body, headers=headers, timeout=TIMEOUT_SECONDS,
                params=params,
            )
        except requests.Timeout:
            raise ApiError(0, "network", "The server took too long to answer. Try again.") from None
        except requests.RequestException:
            raise ApiError(0, "network", "Could not reach the server. Check your internet connection.") from None

        try:
            data = resp.json()
        except ValueError:
            data = {}

        if resp.ok:
            return data
        if resp.status_code == 429:
            raise ApiError(429, "throttled", "Too many attempts. Wait a moment and try again.")
        raise ApiError(
            resp.status_code,
            str(data.get("error", "error")),
            str(data.get("message", "Something went wrong. Try again later.")),
            data.get("field"),
        )

    # ------------------------------------------------------------ auth

    def login(self, email: str, password: str) -> None:
        data = self._request("POST", "/login", {"email": email, "password": password}, auth=False)
        self.session.start(data["token"], data["expires_in"], data["user"])

    def register(self, *, name: str, email: str, password: str, account_type: str,
                 phone: str | None = None, store_name: str | None = None,
                 store_description: str | None = None) -> None:
        body = {"name": name, "email": email, "password": password, "account_type": account_type}
        if phone:
            body["phone"] = phone
        if account_type == "seller":
            body["store_name"] = store_name
            if store_description:
                body["store_description"] = store_description
        data = self._request("POST", "/register", body, auth=False)
        self.session.start(data["token"], data["expires_in"], data["user"])

    def logout(self) -> None:
        self.session.clear()

    # ------------------------------------------------------------ catalog

    def get_categories(self) -> list[dict]:
        return self._request("GET", "/categories")["categories"]

    def search_products(self, *, q: str = "", category_id: int | None = None, sort: str = "newest",
                        in_stock: bool = False, page: int = 1, page_size: int = 20) -> dict:
        params = {"sort": sort, "page": page, "page_size": page_size}
        if q.strip():
            params["q"] = q.strip()[:200]
        if category_id is not None:
            params["category_id"] = int(category_id)
        if in_stock:
            params["in_stock"] = 1
        return self._request("GET", "/products", params=params)

    def get_product(self, product_id: int) -> dict:
        return self._request("GET", f"/products/{int(product_id)}")

    # ------------------------------------------------------------ cart

    def get_cart(self) -> dict:
        return self._request("GET", "/cart")

    def add_to_cart(self, product_id: int) -> dict:
        """Add one unit; repeated calls increase that product's quantity."""
        return self._request("POST", "/cart/items", {"product_id": int(product_id)})

    def set_cart_quantity(self, product_id: int, quantity: int) -> dict:
        return self._request(
            "PATCH", f"/cart/items/{int(product_id)}", {"quantity": int(quantity)}
        )

    def remove_cart_item(self, product_id: int) -> dict:
        return self._request("DELETE", f"/cart/items/{int(product_id)}")

    def checkout(self, address_id: int, card_id: int) -> dict:
        return self._request("POST", "/checkout", {
            "address_id": int(address_id), "card_id": int(card_id),
        })

    # ------------------------------------------------------------ account

    def get_account(self) -> dict:
        return self._request("GET", "/account")

    def update_account(self, **changes) -> dict:
        return self._request("PATCH", "/account", changes)

    def get_addresses(self) -> list[dict]:
        return self._request("GET", "/account/addresses")["addresses"]

    def add_address(self, **address) -> dict:
        return self._request("POST", "/account/addresses", address)

    def update_address(self, address_id: int, **changes) -> dict:
        return self._request("PATCH", f"/account/addresses/{int(address_id)}", changes)

    def delete_address(self, address_id: int) -> dict:
        return self._request("DELETE", f"/account/addresses/{int(address_id)}")

    def get_cards(self) -> list[dict]:
        return self._request("GET", "/account/cards")["cards"]

    def add_card(self, *, holder_name: str, number: str, expiry: str, cvv: str) -> dict:
        return self._request("POST", "/account/cards", {
            "holder_name": holder_name,
            "number": number,
            "expiry": expiry,
            "cvv": cvv,
        })

    def delete_card(self, card_id: int) -> dict:
        return self._request("DELETE", f"/account/cards/{int(card_id)}")

    # ------------------------------------------------------------ orders

    def get_orders(self, *, page: int = 1) -> dict:
        return self._request("GET", "/orders", params={"page": int(page)})

    def get_order(self, order_id: int) -> dict:
        return self._request("GET", f"/orders/{int(order_id)}")

    def cancel_order(self, order_id: int) -> dict:
        return self._request("POST", f"/orders/{int(order_id)}/cancel", {})

    # ------------------------------------------------------------ sales (sellers)

    def get_sales(self, *, status: str | None = None, page: int = 1) -> dict:
        params = {"page": int(page)}
        if status:
            params["status"] = status
        return self._request("GET", "/sales", params=params)

    def update_shipment_status(self, shipment_id: int, status: str, *,
                               carrier: str | None = None, tracking: str | None = None) -> dict:
        body = {"status": status}
        if status == "shipped":
            body["carrier"] = carrier
            body["tracking"] = tracking
        return self._request("POST", f"/sales/shipments/{int(shipment_id)}/status", body)

    # ------------------------------------------------------------ reviews

    def get_reviews(self, product_id: int, *, page: int = 1) -> dict:
        return self._request("GET", f"/products/{int(product_id)}/reviews", params={"page": int(page)})

    def save_review(self, product_id: int, rating: int, comment: str | None = None) -> dict:
        body = {"rating": int(rating)}
        if comment:
            body["comment"] = comment
        return self._request("PUT", f"/products/{int(product_id)}/review", body)

    def delete_review(self, product_id: int) -> dict:
        return self._request("DELETE", f"/products/{int(product_id)}/review")

    def download_image(self, url: str) -> bytes:
        """Fetch an image (HTTPS only, at most 5 MB, must really be an image)."""
        if not url.startswith("https://"):
            raise ApiError(0, "image", "Image URL is not secure")
        try:
            with self._images.get(url, timeout=TIMEOUT_SECONDS, stream=True) as resp:
                if not resp.ok or not resp.headers.get("Content-Type", "").startswith("image/"):
                    raise ApiError(resp.status_code, "image", "Image not available")
                data = bytearray()
                for chunk in resp.iter_content(64 * 1024):
                    data.extend(chunk)
                    if len(data) > MAX_IMAGE_BYTES:
                        raise ApiError(0, "image", "Image is too large")
                return bytes(data)
        except requests.RequestException:
            raise ApiError(0, "network", "Could not download the image") from None

    # ------------------------------------------------------------ seller

    def get_seller_products(self, page: int = 1, q: str = "") -> dict:
        params = {"page": int(page)}
        if q.strip():
            params["q"] = q.strip()[:120]
        return self._request("GET", "/seller/products", params=params)

    def create_seller_product(self, *, category_id: int, name: str, price, stock: int,
                              description: str | None = None) -> dict:
        body = {"category_id": int(category_id), "name": name, "price": str(price), "stock": int(stock)}
        if description:
            body["description"] = description
        return self._request("POST", "/seller/products", body)

    def update_seller_product(self, product_id: int, changes: dict) -> dict:
        body = {k: changes[k] for k in _SELLER_PRODUCT_FIELDS if k in changes}
        if "price" in body:
            body["price"] = str(body["price"])  # money travels as text, never as float
        if not body:
            raise ApiError(400, "validation_error", "There is nothing to change.")
        return self._request("PATCH", f"/seller/products/{int(product_id)}", body)

    def add_product_image(self, product_id: int, data: bytes) -> dict:
        """Upload a photo: ask for a pre-signed POST, send the file to S3, then confirm it.

        The S3 upload uses the image session, which never carries the login token.
        """
        product_id = int(product_id)
        if not isinstance(data, (bytes, bytearray)) or not 0 < len(data) <= MAX_IMAGE_BYTES:
            raise ApiError(400, "validation_error", "The photo must be between 1 byte and 5 MB.")
        content_type = detect_image_type(data)
        if content_type is None:
            raise ApiError(400, "validation_error", "Only JPEG, PNG or WebP photos are accepted.")

        upload = self._request("POST", f"/seller/products/{product_id}/images/upload-url",
                               {"content_type": content_type})
        url, fields, key = upload.get("url"), upload.get("fields"), upload.get("key")
        failed = ApiError(502, "upload", "The photo could not be uploaded. Try again.")
        if not (isinstance(url, str) and url.startswith("https://")
                and isinstance(fields, dict) and isinstance(key, str)):
            raise failed
        try:
            resp = self._images.post(
                url, data=fields, files={"file": ("image", bytes(data), content_type)},
                timeout=TIMEOUT_SECONDS, allow_redirects=False,
            )
        except requests.RequestException:
            raise ApiError(0, "network", "Could not upload the photo. Check your internet connection.") from None
        if not 200 <= resp.status_code < 300:
            raise failed
        return self._request("POST", f"/seller/products/{product_id}/images", {"key": key})

    def set_primary_image(self, product_id: int, image_id: int) -> dict:
        return self._request("PATCH", f"/seller/products/{int(product_id)}/images/{int(image_id)}",
                             {"is_primary": True})

    def delete_product_image(self, product_id: int, image_id: int) -> dict:
        return self._request("DELETE", f"/seller/products/{int(product_id)}/images/{int(image_id)}")
