"""Seller screen "My products": the store's own products, including inactive and out-of-stock ones."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from api_client import ApiClient, ApiError
from ui import format as fmt
from ui.image_loader import ImageLoader
from ui.workers import run_in_background

THUMB_SIZE = (72, 56)


def _plain(text: str, object_name: str | None = None) -> QLabel:
    """A label that never interprets HTML: seller text is shown as typed."""
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    if object_name:
        label.setObjectName(object_name)
    return label


def primary_image_url(product: dict) -> str | None:
    images = product.get("images") or []
    primary = next((i for i in images if i.get("is_primary")), images[0] if images else None)
    return primary.get("url") if primary else None


class SellerProductsPage(QWidget):
    back_requested = Signal()
    new_requested = Signal()
    edit_requested = Signal(dict)
    session_expired = Signal()

    def __init__(self, api: ApiClient, images: ImageLoader, parent=None):
        super().__init__(parent)
        self.api = api
        self.images = images
        self._request_id = 0
        self._page = 1
        self._pages = 1
        self._query = ""

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(12)

        header = QHBoxLayout()
        back = QPushButton("← Continue shopping")
        back.setObjectName("Link")
        back.setCursor(Qt.CursorShape.PointingHandCursor)
        back.clicked.connect(self.back_requested.emit)
        header.addWidget(back)
        header.addStretch(1)
        title = QLabel("My products")
        title.setObjectName("SectionTitle")
        header.addWidget(title)
        header.addStretch(1)
        self.new_button = QPushButton("New product")
        self.new_button.setObjectName("Primary")
        self.new_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_button.clicked.connect(self.new_requested.emit)
        header.addWidget(self.new_button)
        outer.addLayout(header)

        search_row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search my products by name…")
        self.search.setMaxLength(120)
        self.search.setClearButtonEnabled(True)
        self.search.returnPressed.connect(self._on_search)
        search_row.addWidget(self.search, 1)
        self.search_button = QPushButton("Search")
        self.search_button.setObjectName("Secondary")
        self.search_button.clicked.connect(self._on_search)
        search_row.addWidget(self.search_button)
        outer.addLayout(search_row)

        status_row = QHBoxLayout()
        self.status = QLabel()
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)
        status_row.addWidget(self.status, 1)
        self.retry = QPushButton("Try again")
        self.retry.setObjectName("Secondary")
        self.retry.clicked.connect(lambda: self.load())
        self.retry.hide()
        status_row.addWidget(self.retry)
        outer.addLayout(status_row)

        self.empty = QLabel("You have no products yet. Use \"New product\" to add your first one.")
        self.empty.setObjectName("Muted")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.hide()
        outer.addWidget(self.empty)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.rows_host = QWidget()
        self.rows_host.setObjectName("Page")
        self.rows_layout = QVBoxLayout(self.rows_host)
        self.rows_layout.setContentsMargins(0, 0, 8, 0)
        self.rows_layout.setSpacing(8)
        self.rows_layout.addStretch(1)
        self.scroll.setWidget(self.rows_host)
        outer.addWidget(self.scroll, 1)

        pager = QHBoxLayout()
        pager.addStretch(1)
        self.prev_button = QPushButton("← Previous")
        self.prev_button.setObjectName("Secondary")
        self.prev_button.clicked.connect(lambda: self.load(page=self._page - 1))
        pager.addWidget(self.prev_button)
        self.page_label = QLabel()
        self.page_label.setObjectName("Muted")
        pager.addWidget(self.page_label)
        self.next_button = QPushButton("Next →")
        self.next_button.setObjectName("Secondary")
        self.next_button.clicked.connect(lambda: self.load(page=self._page + 1))
        pager.addWidget(self.next_button)
        pager.addStretch(1)
        outer.addLayout(pager)
        self._update_pager()

    # ------------------------------------------------------------ loading

    def load(self, page: int | None = None, notice: str | None = None) -> None:
        if page is not None:
            self._page = max(1, page)
        self._request_id += 1
        request_id = self._request_id
        self.status.setText(notice or "Loading your products…")
        self.retry.hide()
        self.empty.hide()
        self.prev_button.setEnabled(False)
        self.next_button.setEnabled(False)
        current_page, query = self._page, self._query
        run_in_background(
            lambda: self.api.get_seller_products(page=current_page, q=query),
            lambda data: self._on_loaded(request_id, data, notice),
            lambda err: self._on_error(request_id, err),
        )

    def reset(self) -> None:
        """Forget the previous account's products before another account signs in."""
        self._request_id += 1
        self._clear_rows()
        self._page = self._pages = 1
        self._query = ""
        self.search.clear()
        self.status.clear()
        self.retry.hide()
        self.empty.hide()
        self._update_pager()

    def _on_search(self) -> None:
        self._query = self.search.text().strip()
        self.load(page=1)

    def _on_loaded(self, request_id: int, data: dict, notice: str | None) -> None:
        if request_id != self._request_id:
            return  # an older request finished after a newer one: ignore it
        self._clear_rows()
        self._page = int(data["page"])
        self._pages = int(data["pages"])
        items = data["items"]
        total = int(data["total"])
        if items:
            self.status.setText(notice or f"{total} product{'s' if total != 1 else ''}")
        else:
            self.status.setText(notice or "")
        self.empty.setText("No products match that name." if self._query
                           else "You have no products yet. Use \"New product\" to add your first one.")
        self.empty.setVisible(not items)
        for product in items:
            self.rows_layout.insertWidget(self.rows_layout.count() - 1, self._make_row(product))
        self._update_pager()

    def _on_error(self, request_id: int, err: ApiError) -> None:
        if request_id != self._request_id:
            return
        if err.session_expired:
            self.session_expired.emit()
            return
        self._clear_rows()
        self.empty.hide()
        self.status.setText(err.message)
        self.retry.show()
        self._update_pager()

    def _update_pager(self) -> None:
        self.page_label.setText(f"Page {self._page} of {self._pages}")
        self.prev_button.setEnabled(self._page > 1)
        self.next_button.setEnabled(self._page < self._pages)

    def _clear_rows(self) -> None:
        while self.rows_layout.count() > 1:
            item = self.rows_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    # ------------------------------------------------------------ rows

    def _make_row(self, product: dict) -> QWidget:
        frame = QFrame()
        frame.setObjectName("ProductCard")
        row = QHBoxLayout(frame)
        row.setContentsMargins(12, 10, 12, 10)
        row.setSpacing(12)

        thumb = QLabel("No image")
        thumb.setObjectName("ImagePlaceholder")
        thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        thumb.setFixedSize(*THUMB_SIZE)
        row.addWidget(thumb)

        def set_thumb(pixmap, label=thumb):
            label.setText("")
            label.setPixmap(pixmap)

        self.images.load(primary_image_url(product), THUMB_SIZE, set_thumb)

        name = _plain(product["name"], "CardTitle")
        row.addWidget(name, 1)

        price = QLabel(fmt.money(product["price"]))
        price.setObjectName("Price")
        row.addWidget(price)

        stock = QLabel(f"Stock: {int(product['stock'])}")
        stock.setObjectName("Muted")
        row.addWidget(stock)

        state = QLabel("Active" if product["is_active"] else "Inactive")
        state.setObjectName("Badge")
        row.addWidget(state)

        available = bool(product["available"])
        availability = QLabel(fmt.availability(available, product.get("stock")))
        availability.setObjectName("Available" if available else "OutOfStock")
        row.addWidget(availability)

        edit = QPushButton("Edit")
        edit.setObjectName("Secondary")
        edit.setCursor(Qt.CursorShape.PointingHandCursor)
        edit.clicked.connect(lambda _checked=False, item=product: self.edit_requested.emit(item))
        row.addWidget(edit)
        return frame
