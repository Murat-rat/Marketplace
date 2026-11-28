"""seller Lambda: a store manages its own products and photos.

GET    /seller/products?page=&q=
POST   /seller/products
PATCH  /seller/products/{id}
POST   /seller/products/{id}/images/upload-url
POST   /seller/products/{id}/images
PATCH  /seller/products/{id}/images/{image_id}
DELETE /seller/products/{id}/images/{image_id}

Uses MySQL user app_seller (RDS #1 only) and the private IMAGES_BUCKET.
Every route needs a seller token AND a store that is still active in the DB.
Another store's product or image answers 404, exactly like a missing one.
"""

import logging
import re
import uuid

from common import db, validation
from common.auth_jwt import Principal, require_auth
from common.errors import AppError, Conflict, Forbidden, NotFound, ValidationError
from common.http import make_handler, parse_body, parse_query, query_int
from common.s3_urls import image_url

import repository as repo
import storage

logger = logging.getLogger()

PAGE_SIZE = 20
MAX_IMAGES = 5
MAX_STOCK = 100000
MAX_ID = 2**31 - 1

# content type -> extension of the server-chosen key
_EXTENSIONS = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}

# extension -> (content type, test on the first bytes of the file).
# Same rules as FORMATS in backend/images/upload_images.py (copied, not imported;
# ".jpeg" is left out because the server never generates that extension).
FORMATS = {
    ".jpg": ("image/jpeg", lambda b: b[:3] == b"\xff\xd8\xff"),
    ".png": ("image/png", lambda b: b[:8] == b"\x89PNG\r\n\x1a\n"),
    ".webp": ("image/webp", lambda b: b[:4] == b"RIFF" and b[8:12] == b"WEBP"),
}

_PRODUCT_FIELDS = {"category_id", "name", "description", "price", "stock"}
_PATCH_FIELDS = _PRODUCT_FIELDS | {"is_active"}


class ServiceUnavailable(AppError):
    status = 503
    code = "service_unavailable"


# ---------------------------------------------------------------- helpers

def _boolean(body: dict, field: str) -> bool:
    """A real JSON true/false (not "true", 1 or null)."""
    value = body.get(field)
    if not isinstance(value, bool):
        raise ValidationError(f"'{field}' must be true or false", field)
    return value


def _like_pattern(q: str | None) -> str | None:
    if not q or not q.strip():
        return None
    escaped = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _auth(event) -> Principal:
    return require_auth(event, seller=True)


def _check_store(cur, principal: Principal) -> None:
    # The token may outlive a store that was deactivated after login.
    if not repo.seller_is_active(cur, principal.seller_id):
        raise Forbidden("Your store is not active")


def _require_bucket() -> None:
    if not storage.bucket():
        raise ServiceUnavailable("Image uploads are not available right now")


def _own_product(cur, product_id: int, principal: Principal) -> dict:
    row = repo.get_product(cur, product_id, principal.seller_id)
    if row is None:
        raise NotFound("This product does not exist")
    return row


def _check_category(cur, category_id: int) -> None:
    if not repo.category_is_valid(cur, category_id):
        raise ValidationError("'category_id' must be an active subcategory", "category_id")


def _image(row: dict) -> dict:
    # Never return the raw key: only a pre-signed link (or a seed https URL).
    return {
        "id": row["id"],
        "url": image_url(row["url"]),
        "is_primary": bool(row["is_primary"]),
        "sort_order": row["sort_order"],
    }


def _product(row: dict, images: list[dict]) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "description": row["description"] or "",
        "price": row["price"],
        "stock": row["stock"],
        "available": row["stock"] > 0,
        "is_active": bool(row["is_active"]),
        "category_id": row["category_id"],
        "average_rating": row["average_rating"],
        "review_count": row["review_count"],
        "published_at": row["published_at"],
        "images": [_image(i) for i in images],
    }


def _product_fields(body: dict, *, partial: bool) -> dict:
    """Validate the product fields present in `body` (all required unless partial)."""
    out: dict = {}
    if not partial or "category_id" in body:
        out["category_id"] = validation.integer(body, "category_id", min_value=1, max_value=MAX_ID)
    if not partial or "name" in body:
        out["name"] = validation.string(body, "name", max_len=120)
    if "description" in body:
        # null or "" clears it (stored as NULL)
        out["description"] = validation.string(body, "description", max_len=5000, required=False)
    elif not partial:
        out["description"] = None
    if not partial or "price" in body:
        out["price"] = validation.money(body, "price")
    if not partial or "stock" in body:
        out["stock"] = validation.integer(body, "stock", min_value=0, max_value=MAX_STOCK)
    if partial and "is_active" in body:
        out["is_active"] = _boolean(body, "is_active")
    return out


def _delete_object_quietly(key: str) -> None:
    try:
        storage.delete(key)
    except Exception:
        # No key or bucket in the log: only that the cleanup failed.
        logger.warning("Could not delete an image object from S3")


# ---------------------------------------------------------------- products

def list_products(event):
    principal = _auth(event)
    params = parse_query(event, {"page", "q"}, max_len=120)
    page = query_int(params, "page", default=1, min_value=1, max_value=1000)
    like = _like_pattern(params.get("q"))

    with db.transaction(db.CORE) as cur:
        _check_store(cur, principal)
        total, rows = repo.search_products(
            cur, principal.seller_id, like=like, limit=PAGE_SIZE, offset=(page - 1) * PAGE_SIZE,
        )
        images = repo.images_for_products(cur, principal.seller_id, [r["id"] for r in rows])

    by_product: dict[int, list[dict]] = {}
    for img in images:
        by_product.setdefault(img["product_id"], []).append(img)
    return 200, {
        "items": [_product(r, by_product.get(r["id"], [])) for r in rows],
        "page": page,
        "page_size": PAGE_SIZE,
        "total": total,
        "pages": max(1, -(-total // PAGE_SIZE)),
    }


def create_product(event):
    principal = _auth(event)
    body = parse_body(event, _PRODUCT_FIELDS)
    fields = _product_fields(body, partial=False)

    with db.transaction(db.CORE) as cur:
        _check_store(cur, principal)
        _check_category(cur, fields["category_id"])
        product_id = repo.insert_product(cur, principal.seller_id, **fields)
        row = repo.get_product(cur, product_id, principal.seller_id)
    return 201, _product(row, [])


def update_product(event):
    principal = _auth(event)
    product_id = validation.path_id(event, "id")
    body = parse_body(event, _PATCH_FIELDS)
    if not body:
        raise ValidationError("Send at least one field to change")
    changes = _product_fields(body, partial=True)

    with db.transaction(db.CORE) as cur:
        _check_store(cur, principal)
        _own_product(cur, product_id, principal)
        if "category_id" in changes:
            _check_category(cur, changes["category_id"])
        repo.update_product(cur, product_id, principal.seller_id, changes)
        row = repo.get_product(cur, product_id, principal.seller_id)
        images = repo.list_images(cur, product_id, principal.seller_id)
    return 200, _product(row, images)


# ---------------------------------------------------------------- images

def upload_url(event):
    principal = _auth(event)
    product_id = validation.path_id(event, "id")
    body = parse_body(event, {"content_type"})
    content_type = validation.choice(body, "content_type", set(_EXTENSIONS))
    _require_bucket()

    with db.transaction(db.CORE) as cur:
        _check_store(cur, principal)
        _own_product(cur, product_id, principal)
        if len(repo.list_images(cur, product_id, principal.seller_id)) >= MAX_IMAGES:
            raise Conflict(f"A product can have at most {MAX_IMAGES} photos")

    key = f"products/{product_id}/{uuid.uuid4().hex}{_EXTENSIONS[content_type]}"
    post = storage.presigned_post(key, content_type)
    return 200, {
        "url": post["url"],
        "fields": post["fields"],
        "key": key,
        "expires_in": storage.POST_EXPIRES_SECONDS,
    }


def _validate_uploaded_object(key: str, ext: str) -> None:
    """Check size, Content-Type and magic bytes. Deletes the object if anything is wrong."""
    meta = storage.head(key)
    if meta is None:
        raise ValidationError("The photo was not uploaded", "key")
    content_type, looks_right = FORMATS[ext]
    ok = 1 <= meta["size"] <= storage.MAX_BYTES and meta["content_type"] == content_type
    if ok:
        ok = looks_right(storage.read_head(key, 16))
    if not ok:
        _delete_object_quietly(key)
        raise ValidationError("The file is not a valid image of up to 5 MB", "key")


def confirm_image(event):
    principal = _auth(event)
    product_id = validation.path_id(event, "id")
    body = parse_body(event, {"key"})
    key = validation.string(body, "key", max_len=255, strip=False)
    # Checked against the product in the URL BEFORE any S3 call.
    match = re.fullmatch(rf"products/{product_id}/[0-9a-f]{{32}}\.(jpg|png|webp)", key)
    if match is None:
        raise ValidationError("Invalid photo key", "key")
    ext = "." + match.group(1)
    _require_bucket()

    with db.transaction(db.CORE) as cur:
        _check_store(cur, principal)
        _own_product(cur, product_id, principal)
        if repo.image_key_exists(cur, key):
            raise Conflict("This photo is already registered")
        full = len(repo.list_images(cur, product_id, principal.seller_id)) >= MAX_IMAGES
    if full:
        _delete_object_quietly(key)
        raise Conflict(f"A product can have at most {MAX_IMAGES} photos")

    _validate_uploaded_object(key, ext)

    # Re-check under a lock: two uploads at once must not make a 6th photo.
    with db.transaction(db.CORE) as cur:
        _own_product(cur, product_id, principal)
        images = repo.list_images(cur, product_id, principal.seller_id, lock=True)
        if repo.image_key_exists(cur, key):
            raise Conflict("This photo is already registered")
        if len(images) >= MAX_IMAGES:
            full = True
        else:
            is_primary = not images
            sort_order = max((i["sort_order"] for i in images), default=-1) + 1
            image_id = repo.insert_image(cur, product_id, key, is_primary=is_primary, sort_order=sort_order)
    if full:
        _delete_object_quietly(key)
        raise Conflict(f"A product can have at most {MAX_IMAGES} photos")

    return 201, _image({"id": image_id, "url": key, "is_primary": is_primary, "sort_order": sort_order})


def make_primary(event):
    principal = _auth(event)
    product_id = validation.path_id(event, "id")
    image_id = validation.path_id(event, "image_id")
    body = parse_body(event, {"is_primary"})
    if body.get("is_primary") is not True:
        raise ValidationError("'is_primary' must be true", "is_primary")

    with db.transaction(db.CORE) as cur:
        _check_store(cur, principal)
        _own_product(cur, product_id, principal)
        image = repo.get_image(cur, image_id, product_id, principal.seller_id)
        if image is None:
            raise NotFound("This photo does not exist")
        repo.set_primary(cur, product_id, image_id)
    return 200, _image({**image, "is_primary": True})


def delete_image(event):
    principal = _auth(event)
    product_id = validation.path_id(event, "id")
    image_id = validation.path_id(event, "image_id")

    with db.transaction(db.CORE) as cur:
        _check_store(cur, principal)
        _own_product(cur, product_id, principal)
        image = repo.get_image(cur, image_id, product_id, principal.seller_id)
        if image is None:
            raise NotFound("This photo does not exist")
        # Only objects uploaded for THIS product are deleted from S3. Seed rows use
        # shared "catalog/..." keys or https URLs: only their row goes away.
        owns_object = image["url"].startswith(f"products/{product_id}/")
        if owns_object:
            _require_bucket()
        repo.delete_image(cur, product_id, image_id)
        if image["is_primary"]:
            repo.promote_first_image(cur, product_id)

    if owns_object:
        _delete_object_quietly(image["url"])
    return 200, {"id": image_id, "deleted": True}


lambda_handler = make_handler({
    "GET /seller/products": list_products,
    "POST /seller/products": create_product,
    "PATCH /seller/products/{id}": update_product,
    "POST /seller/products/{id}/images/upload-url": upload_url,
    "POST /seller/products/{id}/images": confirm_image,
    "PATCH /seller/products/{id}/images/{image_id}": make_primary,
    "DELETE /seller/products/{id}/images/{image_id}": delete_image,
})
