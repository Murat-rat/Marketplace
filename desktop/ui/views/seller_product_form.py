"""Seller screen "Product form": create or edit one of the store's products and its photos.

The checks here are only for quick feedback; the seller Lambda repeats all of
them (ownership, category, price, stock, photo content).
"""

import os
from decimal import Decimal

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSpinBox,
    QVBoxLayout, QWidget,
)

import validation
from api_client import MAX_IMAGE_BYTES, ApiClient, ApiError, detect_image_type
from ui.image_loader import ImageLoader
from ui.widgets import Field, MessageBox
from ui.workers import run_in_background

MAX_PHOTOS = 5
MAX_STOCK = 100000
PHOTO_SIZE = (120, 90)


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.deleteLater()


def _labelled(title: str, widget: QWidget) -> tuple[QWidget, QLabel]:
    """Label + widget + inline error, like ui.widgets.Field but for any input."""
    box = QWidget()
    layout = QVBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(4)
    label = QLabel(title)
    label.setObjectName("FieldLabel")
    label.setBuddy(widget)
    layout.addWidget(label)
    layout.addWidget(widget)
    error = QLabel()
    error.setObjectName("FieldError")
    error.setWordWrap(True)
    error.hide()
    layout.addWidget(error)
    return box, error


def _show_error(label: QLabel, message: str | None) -> None:
    label.setText(message or "")
    label.setVisible(bool(message))


def _sorted_images(images: list[dict]) -> list[dict]:
    return sorted(images, key=lambda i: (not i.get("is_primary"), i.get("sort_order", 0), i["id"]))


class SellerProductForm(QWidget):
    back_requested = Signal()
    saved = Signal()
    session_expired = Signal()

    def __init__(self, api: ApiClient, images: ImageLoader, parent=None):
        super().__init__(parent)
        self.api = api
        self.images = images
        self._product: dict | None = None
        self._images: list[dict] = []
        self._busy = False
        self._form_id = 0          # changes on every open: late answers for another product are ignored
        self._categories_request = 0
        self.setObjectName("Page")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(12)

        header = QHBoxLayout()
        self.back_button = QPushButton("← My products")
        self.back_button.setObjectName("Link")
        self.back_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_button.clicked.connect(self.back_requested.emit)
        header.addWidget(self.back_button)
        header.addStretch(1)
        self.title = QLabel("New product")
        self.title.setObjectName("SectionTitle")
        header.addWidget(self.title)
        header.addStretch(1)
        outer.addLayout(header)

        self.message = MessageBox()
        self.notice = MessageBox("notice")
        outer.addWidget(self.message)
        outer.addWidget(self.notice)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        content.setObjectName("Page")
        self.content = QVBoxLayout(content)
        self.content.setSpacing(14)
        self.content.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

        self._build_details()
        self._build_photos()
        self._update_photo_controls()

    # ------------------------------------------------------------ layout

    def _card(self, title: str) -> QVBoxLayout:
        frame = QFrame()
        frame.setObjectName("Card")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(10)
        heading = QLabel(title)
        heading.setObjectName("SectionTitle")
        layout.addWidget(heading)
        self.content.addWidget(frame)
        return layout

    def _build_details(self) -> None:
        layout = self._card("Details")
        self.category = QComboBox()
        category_box, self.category_error = _labelled("Category", self.category)
        layout.addWidget(category_box)

        self.name = Field("Name", max_length=120)
        layout.addWidget(self.name)
        self.price = Field("Price", max_length=12, placeholder="250.50")
        layout.addWidget(self.price)

        self.stock = QSpinBox()
        self.stock.setRange(0, MAX_STOCK)
        stock_box, self.stock_error = _labelled("Stock", self.stock)
        layout.addWidget(stock_box)

        self.description = Field("Description", multiline=True, placeholder="Optional")
        self.description.input.setFixedHeight(110)
        layout.addWidget(self.description)

        self.active = QCheckBox("Active (visible in the catalog)")
        self.active.hide()  # only when editing
        layout.addWidget(self.active)

        buttons = QHBoxLayout()
        self.save_button = QPushButton("Create product")
        self.save_button.setObjectName("Primary")
        self.save_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_button.clicked.connect(self._save)
        buttons.addWidget(self.save_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)

    def _build_photos(self) -> None:
        layout = self._card("Photos")
        self.photos_hint = QLabel()
        self.photos_hint.setObjectName("Muted")
        self.photos_hint.setWordWrap(True)
        layout.addWidget(self.photos_hint)
        self.photos_message = MessageBox()
        layout.addWidget(self.photos_message)

        self.photos_widget = QWidget()
        self.photos_host = QHBoxLayout(self.photos_widget)
        self.photos_host.setContentsMargins(0, 0, 0, 0)
        self.photos_host.setSpacing(10)
        layout.addWidget(self.photos_widget)

        self.add_photo_button = QPushButton("Add photo")
        self.add_photo_button.setObjectName("Secondary")
        self.add_photo_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_photo_button.clicked.connect(self._add_photo)
        layout.addWidget(self.add_photo_button, 0, Qt.AlignmentFlag.AlignLeft)

    # ------------------------------------------------------------ open

    def open_new(self) -> None:
        self._start(None)
        self.title.setText("New product")
        self.save_button.setText("Create product")
        self.active.hide()
        self._load_categories(select=None)

    def open_edit(self, product: dict) -> None:
        self._start(dict(product))
        self._show_product(self._product)
        self._load_categories(select=int(product["category_id"]))

    def _start(self, product: dict | None) -> None:
        self._form_id += 1
        self._product = product
        self._images = list(product.get("images") or []) if product else []
        self._busy = False
        for field in (self.name, self.price, self.description):
            field.clear()
        self.stock.setValue(0)
        self.active.setChecked(True)
        _show_error(self.category_error, None)
        _show_error(self.stock_error, None)
        self.message.show_message(None)
        self.notice.show_message(None)
        self.photos_message.show_message(None)
        self._set_busy(False)
        self._render_photos()

    def _show_product(self, product: dict) -> None:
        self.title.setText("Edit product")
        self.save_button.setText("Save changes")
        self.name.input.setText(product["name"])
        self.price.input.setText(str(product["price"]))
        self.stock.setValue(int(product["stock"]))
        self.description.input.setPlainText(product.get("description") or "")
        self.active.setChecked(bool(product["is_active"]))
        self.active.show()
        self._select_category(int(product["category_id"]))

    # ------------------------------------------------------------ categories

    def _load_categories(self, select: int | None) -> None:
        self._categories_request += 1
        request_id = self._categories_request
        self.category.clear()
        self.category.addItem("Loading categories…", None)
        run_in_background(
            self.api.get_categories,
            lambda rows: self._fill_categories(request_id, rows, select),
            lambda err: self._categories_failed(request_id, err),
        )

    def _fill_categories(self, request_id: int, rows: list[dict], select: int | None) -> None:
        if request_id != self._categories_request:
            return
        names = {c["id"]: c["name"] for c in rows}
        options = sorted(
            (f"{names.get(c['parent_category_id'], '…')} › {c['name']}", int(c["id"]))
            for c in rows if c.get("parent_category_id")  # products go in subcategories only
        )
        self.category.clear()
        self.category.addItem("Choose a category…", None)
        for label, category_id in options:
            self.category.addItem(label, category_id)
        if select is not None:
            self._select_category(select)

    def _select_category(self, category_id: int) -> None:
        index = self.category.findData(category_id)
        if index < 0:
            if self.category.count() == 1 and self.category.itemData(0) is None \
                    and self.category.itemText(0).startswith("Loading"):
                return  # the list is still loading; it selects the category when it arrives
            # e.g. a category that is no longer listed: keep it unless the seller picks another
            self.category.addItem(f"Current category (#{category_id})", category_id)
            index = self.category.count() - 1
        self.category.setCurrentIndex(index)

    def _categories_failed(self, request_id: int, err: ApiError) -> None:
        if request_id != self._categories_request:
            return
        if err.session_expired:
            self.session_expired.emit()
            return
        self.category.clear()
        self.category.addItem("Categories unavailable", None)
        self.message.show_message(f"Categories unavailable: {err.message}")

    # ------------------------------------------------------------ save

    def _save(self) -> None:
        if self._busy:
            return
        category_id = self.category.currentData()
        name, price_text = self.name.text(), self.price.text()
        description = self.description.text()
        errors = {
            "category_id": None if category_id is not None else "Choose a category.",
            "name": validation.product_name(name),
            "price": validation.price(price_text),
            "stock": validation.stock(self.stock.value()),
            "description": validation.product_description(description),
        }
        self._show_field_errors(errors)
        if any(errors.values()):
            return

        values = {
            "category_id": int(category_id),
            "name": name.strip(),
            "description": description.strip(),
            "price": f"{Decimal(price_text.strip()):.2f}",
            "stock": self.stock.value(),
        }
        if self._product is None:
            operation = lambda: self.api.create_seller_product(  # noqa: E731
                category_id=values["category_id"], name=values["name"], price=values["price"],
                stock=values["stock"], description=values["description"] or None,
            )
        else:
            changes = self._changed_fields(values)
            if not changes:
                self.notice.show_message("Nothing to change.")
                return
            product_id = int(self._product["id"])
            operation = lambda: self.api.update_seller_product(product_id, changes)  # noqa: E731

        self.message.show_message(None)
        self.notice.show_message("Saving…")
        self._set_busy(True)
        form_id = self._form_id
        run_in_background(operation, lambda p: self._saved(form_id, p), lambda e: self._save_failed(form_id, e))

    def _changed_fields(self, values: dict) -> dict:
        original = self._product
        changes = {}
        if values["category_id"] != int(original["category_id"]):
            changes["category_id"] = values["category_id"]
        if values["name"] != original["name"]:
            changes["name"] = values["name"]
        if values["description"] != (original.get("description") or ""):
            changes["description"] = values["description"] or None
        if Decimal(values["price"]) != Decimal(str(original["price"])):
            changes["price"] = values["price"]
        if values["stock"] != int(original["stock"]):
            changes["stock"] = values["stock"]
        if self.active.isChecked() != bool(original["is_active"]):
            changes["is_active"] = self.active.isChecked()
        return changes

    def _show_field_errors(self, errors: dict) -> None:
        _show_error(self.category_error, errors.get("category_id"))
        self.name.set_error(errors.get("name"))
        self.price.set_error(errors.get("price"))
        _show_error(self.stock_error, errors.get("stock"))
        self.description.set_error(errors.get("description"))

    def _saved(self, form_id: int, product: dict) -> None:
        if form_id != self._form_id:
            return
        created = self._product is None
        self._product = dict(product)
        self._images = list(product.get("images") or [])
        self._set_busy(False)
        self._show_product(self._product)
        self._render_photos()
        self.notice.show_message("Product created. You can add photos now." if created else "Changes saved.")
        self.saved.emit()

    def _save_failed(self, form_id: int, err: ApiError) -> None:
        if form_id != self._form_id:
            return
        self._set_busy(False)
        self.notice.show_message(None)
        if err.session_expired:
            self.session_expired.emit()
            return
        if err.field in ("category_id", "name", "price", "stock", "description"):
            self._show_field_errors({err.field: err.message})
        else:
            self.message.show_message(err.message)

    # ------------------------------------------------------------ photos

    def _render_photos(self) -> None:
        _clear_layout(self.photos_host)
        for image in _sorted_images(self._images):
            self.photos_host.addWidget(self._make_tile(image))
        self.photos_host.addStretch(1)
        self._update_photo_controls()

    def _make_tile(self, image: dict) -> QWidget:
        tile = QFrame()
        tile.setObjectName("ProductCard")
        layout = QVBoxLayout(tile)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(4)

        picture = QLabel("No preview")
        picture.setObjectName("ImagePlaceholder")
        picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        picture.setFixedSize(*PHOTO_SIZE)
        layout.addWidget(picture)

        def set_picture(pixmap, label=picture):
            label.setText("")
            label.setPixmap(pixmap)

        self.images.load(image.get("url"), PHOTO_SIZE, set_picture)

        image_id = int(image["id"])
        if image.get("is_primary"):
            badge = QLabel("Primary")
            badge.setObjectName("Badge")
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(badge)
        else:
            primary = QPushButton("Make primary")
            primary.setObjectName("Link")
            primary.clicked.connect(lambda _checked=False, iid=image_id: self._make_primary(iid))
            layout.addWidget(primary)
        remove = QPushButton("Remove")
        remove.setObjectName("Link")
        remove.clicked.connect(lambda _checked=False, iid=image_id: self._remove_photo(iid))
        layout.addWidget(remove)
        return tile

    def _update_photo_controls(self) -> None:
        exists = self._product is not None
        if not exists:
            self.photos_hint.setText("Save the product first to add photos.")
        else:
            self.photos_hint.setText(f"{len(self._images)} of {MAX_PHOTOS} photos. "
                                     "JPEG, PNG or WebP, up to 5 MB each.")
        self.add_photo_button.setEnabled(exists and not self._busy and len(self._images) < MAX_PHOTOS)
        self.photos_widget.setEnabled(exists and not self._busy)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.save_button.setEnabled(not busy)
        self._update_photo_controls()

    def _choose_file(self) -> str:
        """Ask for a photo file (replaced in tests: the dialog is modal)."""
        path, _filter = QFileDialog.getOpenFileName(
            self, "Choose a photo", "", "Images (*.jpg *.jpeg *.png *.webp)"
        )
        return path

    def _read_photo(self, path: str) -> bytes | None:
        """Read and check a photo before sending anything; show the problem otherwise."""
        try:
            size = os.path.getsize(path)
            if not 0 < size <= MAX_IMAGE_BYTES:
                self.photos_message.show_message("The photo must be between 1 byte and 5 MB.")
                return None
            with open(path, "rb") as file:
                data = file.read(MAX_IMAGE_BYTES + 1)
        except OSError:
            self.photos_message.show_message("That file could not be read.")
            return None
        if not 0 < len(data) <= MAX_IMAGE_BYTES:
            self.photos_message.show_message("The photo must be between 1 byte and 5 MB.")
            return None
        if detect_image_type(data) is None:
            self.photos_message.show_message("Only JPEG, PNG or WebP photos are accepted.")
            return None
        return data

    def _add_photo(self) -> None:
        if self._busy or self._product is None or len(self._images) >= MAX_PHOTOS:
            return
        path = self._choose_file()
        if not path:
            return
        self.photos_message.show_message(None)
        data = self._read_photo(path)
        if data is None:
            return
        product_id = int(self._product["id"])
        self._photo_request(lambda: self.api.add_product_image(product_id, data), self._photo_added,
                            "Uploading photo…")

    def _make_primary(self, image_id: int) -> None:
        if self._busy or self._product is None:
            return
        product_id = int(self._product["id"])
        self._photo_request(lambda: self.api.set_primary_image(product_id, image_id),
                            lambda _result: self._primary_set(image_id), "Updating photos…")

    def _remove_photo(self, image_id: int) -> None:
        if self._busy or self._product is None:
            return
        product_id = int(self._product["id"])
        self._photo_request(lambda: self.api.delete_product_image(product_id, image_id),
                            lambda _result: self._photo_removed(image_id), "Removing photo…")

    def _photo_request(self, operation, on_done, progress: str) -> None:
        self.photos_message.show_message(None)
        self.notice.show_message(progress)
        self._set_busy(True)
        form_id = self._form_id

        def done(result):
            if form_id != self._form_id:
                return
            self._set_busy(False)
            self.notice.show_message(None)
            on_done(result)
            self._render_photos()
            self.saved.emit()  # the list shows the primary photo: let it refresh

        run_in_background(operation, done, lambda err: self._photo_failed(form_id, err))

    def _photo_added(self, image: dict) -> None:
        if image.get("is_primary"):
            for other in self._images:
                other["is_primary"] = False
        self._images.append(dict(image))
        self.notice.show_message("Photo added.")

    def _primary_set(self, image_id: int) -> None:
        for image in self._images:
            image["is_primary"] = int(image["id"]) == image_id

    def _photo_removed(self, image_id: int) -> None:
        removed = next((i for i in self._images if int(i["id"]) == image_id), None)
        self._images = [i for i in self._images if int(i["id"]) != image_id]
        if removed and removed.get("is_primary") and self._images:
            # Same rule as the server: the lowest sort_order becomes primary.
            min(self._images, key=lambda i: (i.get("sort_order", 0), i["id"]))["is_primary"] = True

    def _photo_failed(self, form_id: int, err: ApiError) -> None:
        if form_id != self._form_id:
            return
        self._set_busy(False)
        self.notice.show_message(None)
        if err.session_expired:
            self.session_expired.emit()
            return
        self.photos_message.show_message(err.message)
