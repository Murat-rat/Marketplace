"""Buyer order list and detail screen."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton, QScrollArea,
    QStackedWidget, QVBoxLayout, QWidget,
)

from api_client import ApiClient, ApiError
from ui import format as fmt
from ui.image_loader import ImageLoader
from ui.workers import run_in_background


STATUS_LABELS = {
    "pending": "Pending",
    "paid": "Paid",
    "shipped": "Shipped",
    "delivered": "Delivered",
    "cancelled": "Cancelled",
    "preparing": "Preparing",
    "in_transit": "In transit",
    "returned": "Returned",
    "approved": "Approved",
    "rejected": "Rejected",
    "refunded": "Refunded",
}


def _plain(text: str, object_name: str | None = None) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    if object_name:
        label.setObjectName(object_name)
    return label


class OrdersPage(QWidget):
    back_requested = Signal()
    session_expired = Signal()

    def __init__(self, api: ApiClient, images: ImageLoader, parent=None):
        super().__init__(parent)
        self.api = api
        self.images = images
        self._request_id = 0
        self._page = self._pages = 1
        self._current_order_id: int | None = None
        self._list_dirty = False
        self._busy = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack)
        self._build_list()
        self._build_detail()

    def _build_list(self) -> None:
        self.list_view = QWidget()
        layout = QVBoxLayout(self.list_view)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        header = QHBoxLayout()
        back = QPushButton("← Continue shopping")
        back.setObjectName("Link")
        back.clicked.connect(self.back_requested.emit)
        header.addWidget(back)
        header.addStretch(1)
        title = QLabel("My orders")
        title.setObjectName("SectionTitle")
        header.addWidget(title)
        header.addStretch(1)
        layout.addLayout(header)

        self.list_status = QLabel()
        self.list_status.setObjectName("Muted")
        self.list_status.setWordWrap(True)
        layout.addWidget(self.list_status)
        self.list_retry = QPushButton("Try again")
        self.list_retry.setObjectName("Secondary")
        self.list_retry.clicked.connect(lambda: self.load(self._page))
        self.list_retry.hide()
        layout.addWidget(self.list_retry, alignment=Qt.AlignmentFlag.AlignLeft)
        self.empty = QLabel("You have no orders yet. Completed checkouts will appear here.")
        self.empty.setObjectName("Muted")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.hide()
        layout.addWidget(self.empty)

        self.list_scroll = QScrollArea()
        self.list_scroll.setWidgetResizable(True)
        self.list_scroll.setFrameShape(QFrame.Shape.NoFrame)
        host = QWidget()
        host.setObjectName("Page")
        self.rows = QVBoxLayout(host)
        self.rows.setContentsMargins(0, 0, 8, 0)
        self.rows.setSpacing(10)
        self.rows.addStretch(1)
        self.list_scroll.setWidget(host)
        layout.addWidget(self.list_scroll, 1)

        pager = QHBoxLayout()
        pager.addStretch(1)
        self.previous = QPushButton("Previous")
        self.previous.setObjectName("Secondary")
        self.previous.clicked.connect(lambda: self.load(self._page - 1))
        pager.addWidget(self.previous)
        self.page_label = QLabel()
        self.page_label.setObjectName("Muted")
        pager.addWidget(self.page_label)
        self.next = QPushButton("Next")
        self.next.setObjectName("Secondary")
        self.next.clicked.connect(lambda: self.load(self._page + 1))
        pager.addWidget(self.next)
        pager.addStretch(1)
        layout.addLayout(pager)
        self.stack.addWidget(self.list_view)
        self._update_pager()

    def _build_detail(self) -> None:
        self.detail_view = QWidget()
        layout = QVBoxLayout(self.detail_view)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        header = QHBoxLayout()
        back = QPushButton("← Back to orders")
        back.setObjectName("Link")
        back.clicked.connect(self._back_to_list)
        header.addWidget(back)
        header.addStretch(1)
        self.detail_title = QLabel("Order details")
        self.detail_title.setObjectName("SectionTitle")
        header.addWidget(self.detail_title)
        header.addStretch(1)
        layout.addLayout(header)

        self.detail_status = QLabel()
        self.detail_status.setObjectName("Muted")
        self.detail_status.setWordWrap(True)
        layout.addWidget(self.detail_status)
        self.detail_retry = QPushButton("Try again")
        self.detail_retry.setObjectName("Secondary")
        self.detail_retry.clicked.connect(self._retry_detail)
        self.detail_retry.hide()
        layout.addWidget(self.detail_retry, alignment=Qt.AlignmentFlag.AlignLeft)

        self.detail_scroll = QScrollArea()
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        host = QWidget()
        host.setObjectName("Page")
        self.detail_content = QVBoxLayout(host)
        self.detail_content.setContentsMargins(0, 0, 8, 0)
        self.detail_content.setSpacing(10)
        self.detail_content.addStretch(1)
        self.detail_scroll.setWidget(host)
        layout.addWidget(self.detail_scroll, 1)
        self.stack.addWidget(self.detail_view)

    # ------------------------------------------------------------ lifecycle

    def load(self, page: int = 1, notice: str | None = None) -> None:
        self.stack.setCurrentWidget(self.list_view)
        self._page = max(1, int(page))
        self._request_id += 1
        request_id = self._request_id
        self.list_status.setText(notice or "Loading your orders…")
        self.list_retry.hide()
        self.empty.hide()
        self.list_scroll.setEnabled(False)
        run_in_background(
            lambda: self.api.get_orders(page=self._page),
            lambda data: self._orders_loaded(request_id, data, notice),
            lambda err: self._list_failed(request_id, err),
        )

    def reset(self) -> None:
        self._request_id += 1
        self._clear(self.rows)
        self._clear(self.detail_content)
        self._page = self._pages = 1
        self._current_order_id = None
        self._list_dirty = self._busy = False
        self.list_status.clear()
        self.detail_status.clear()
        self.empty.hide()
        self.list_retry.hide()
        self.detail_retry.hide()
        self.stack.setCurrentWidget(self.list_view)
        self._update_pager()

    # ------------------------------------------------------------ list

    def _orders_loaded(self, request_id: int, data: dict, notice: str | None) -> None:
        if request_id != self._request_id:
            return
        self._clear(self.rows)
        self._page, self._pages = int(data["page"]), int(data["pages"])
        orders = data["orders"]
        self.list_status.setText(notice or (f"{data['total']} order(s)" if orders else ""))
        self.empty.setVisible(not orders)
        self.list_scroll.setEnabled(True)
        self._list_dirty = False
        for order in orders:
            self.rows.insertWidget(self.rows.count() - 1, self._order_card(order))
        self._update_pager()

    def _list_failed(self, request_id: int, err: ApiError) -> None:
        if request_id != self._request_id:
            return
        if err.session_expired:
            self.session_expired.emit()
            return
        self.list_scroll.setEnabled(True)
        self.empty.hide()
        self.list_status.setText(err.message)
        self.list_retry.show()

    def _order_card(self, order: dict) -> QWidget:
        card = QFrame()
        card.setObjectName("Card")
        row = QHBoxLayout(card)
        row.setContentsMargins(14, 12, 14, 12)
        text = QVBoxLayout()
        heading = QLabel(f"Order #{int(order['id'])}")
        heading.setObjectName("FieldLabel")
        text.addWidget(heading)
        date = str(order.get("created_at") or "")[:10]
        text.addWidget(_plain(
            f"{date} · {int(order['item_count'])} item(s) · {fmt.money(order['total'])}", "Muted"
        ))
        row.addLayout(text, 1)
        badge = QLabel(STATUS_LABELS.get(order["status"], str(order["status"]).title()))
        badge.setObjectName("Badge")
        row.addWidget(badge)
        view = QPushButton("View details")
        view.setObjectName("Secondary")
        view.clicked.connect(lambda _checked=False, oid=int(order["id"]): self.open_order(oid))
        row.addWidget(view)
        return card

    def _update_pager(self) -> None:
        self.page_label.setText(f"Page {self._page} of {self._pages}")
        self.previous.setEnabled(self._page > 1)
        self.next.setEnabled(self._page < self._pages)

    # ------------------------------------------------------------ detail

    def open_order(self, order_id: int) -> None:
        self._current_order_id = int(order_id)
        self.stack.setCurrentWidget(self.detail_view)
        self._load_detail()

    def _load_detail(self, notice: str | None = None) -> None:
        if self._current_order_id is None:
            return
        self._request_id += 1
        request_id = self._request_id
        order_id = self._current_order_id
        self._clear(self.detail_content)
        self.detail_title.setText(f"Order #{order_id}")
        self.detail_status.setText(notice or "Loading order details…")
        self.detail_retry.hide()
        self.detail_scroll.setEnabled(False)
        run_in_background(
            lambda: self.api.get_order(order_id),
            lambda data: self._detail_loaded(request_id, data, notice),
            lambda err: self._detail_failed(request_id, err),
        )

    def _detail_loaded(self, request_id: int, order: dict, notice: str | None) -> None:
        if request_id != self._request_id:
            return
        self.detail_status.setText(notice or "")
        self.detail_scroll.setEnabled(True)
        self._clear(self.detail_content)

        summary = QFrame()
        summary.setObjectName("Card")
        summary_layout = QVBoxLayout(summary)
        date = str(order.get("created_at") or "")[:10]
        summary_layout.addWidget(_plain(
            f"Placed {date} · Status: {STATUS_LABELS.get(order['status'], order['status'])}", "FieldLabel"
        ))
        summary_layout.addWidget(_plain(f"Ship to: {order['shipping_address']}", "Muted"))
        payment = STATUS_LABELS.get(order.get("payment_status"), order.get("payment_status") or "Not available")
        summary_layout.addWidget(_plain(f"Payment: {payment}", "Muted"))
        summary_layout.addWidget(_plain(f"Total: {fmt.money(order['total'])}", "FieldLabel"))
        self.detail_content.insertWidget(self.detail_content.count() - 1, summary)

        items_card = QFrame()
        items_card.setObjectName("Card")
        items_layout = QVBoxLayout(items_card)
        title = QLabel("Items")
        title.setObjectName("FieldLabel")
        items_layout.addWidget(title)
        for item in order["items"]:
            items_layout.addWidget(self._item_row(item))
        self.detail_content.insertWidget(self.detail_content.count() - 1, items_card)

        shipments_card = QFrame()
        shipments_card.setObjectName("Card")
        shipments_layout = QVBoxLayout(shipments_card)
        title = QLabel("Shipments")
        title.setObjectName("FieldLabel")
        shipments_layout.addWidget(title)
        if not order["shipments"]:
            shipments_layout.addWidget(_plain("No active shipments.", "Muted"))
        for shipment in order["shipments"]:
            label = STATUS_LABELS.get(shipment["status"], shipment["status"])
            details = f"Shipment #{int(shipment['id'])} · {label}"
            if shipment.get("carrier"):
                details += f" · {shipment['carrier']} · {shipment.get('tracking_number') or 'No tracking'}"
            shipments_layout.addWidget(_plain(details, "Muted"))
        self.detail_content.insertWidget(self.detail_content.count() - 1, shipments_card)

        can_cancel = order["status"] in {"pending", "paid"} and all(
            shipment["status"] == "preparing" for shipment in order["shipments"]
        )
        if can_cancel:
            self.cancel_button = QPushButton("Cancel order")
            self.cancel_button.setObjectName("Danger")
            self.cancel_button.clicked.connect(self._confirm_cancel)
            self.detail_content.insertWidget(self.detail_content.count() - 1, self.cancel_button)

    def _item_row(self, item: dict) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 4, 0, 4)
        photo = QLabel("Photo")
        photo.setObjectName("ImagePlaceholder")
        photo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        photo.setFixedSize(64, 64)
        layout.addWidget(photo)
        self.images.load(item.get("image_url"), (64, 64), photo.setPixmap)
        layout.addWidget(_plain(
            f"{int(item['quantity'])} × {item['name']}\n{STATUS_LABELS.get(item['status'], item['status'])}",
        ), 1)
        layout.addWidget(QLabel(fmt.money(item["unit_price"])))
        return row

    def _detail_failed(self, request_id: int, err: ApiError) -> None:
        if request_id != self._request_id:
            return
        if err.session_expired:
            self.session_expired.emit()
            return
        self.detail_scroll.setEnabled(True)
        self.detail_status.setText(err.message)
        self.detail_retry.show()

    def _retry_detail(self) -> None:
        self._load_detail()

    def _back_to_list(self) -> None:
        if self._list_dirty:
            self.load(self._page)
        else:
            self.stack.setCurrentWidget(self.list_view)

    # ------------------------------------------------------------ cancellation

    def _confirm_cancel(self) -> None:
        if self._busy or self._current_order_id is None:
            return
        answer = QMessageBox.question(
            self, "Cancel order", "Cancel this order and restore its items to stock?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._busy = True
        self.cancel_button.setEnabled(False)
        self.detail_status.setText("Cancelling order…")
        order_id = self._current_order_id
        run_in_background(
            lambda: self.api.cancel_order(order_id),
            self._cancelled,
            self._cancel_failed,
        )

    def _cancelled(self, result: dict) -> None:
        self._busy = False
        self._list_dirty = True
        notice = "Order cancelled."
        if result.get("refunded"):
            notice = "Order cancelled and payment refunded."
        self._load_detail(notice)

    def _cancel_failed(self, err: ApiError) -> None:
        self._busy = False
        if err.session_expired:
            self.session_expired.emit()
            return
        if hasattr(self, "cancel_button"):
            self.cancel_button.setEnabled(True)
        self.detail_status.setText(err.message)

    @staticmethod
    def _clear(layout: QVBoxLayout) -> None:
        while layout.count() > 1:
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
