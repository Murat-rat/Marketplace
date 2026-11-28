"""Seller screen: shipments of the seller's sales and the buttons to move them forward.

The server decides everything (ownership, allowed transitions, refunds); the
buttons shown here only mirror the allowed moves so the seller is not offered
something that will be rejected.
"""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QScrollArea,
    QVBoxLayout, QWidget,
)

from api_client import ApiClient, ApiError
from ui import format as fmt
from ui.workers import run_in_background

STATUS_LABELS = {
    "preparing": "Preparing",
    "shipped": "Shipped",
    "in_transit": "In transit",
    "delivered": "Delivered",
    "returned": "Returned",
}

# Same moves sp_update_shipment_status allows.
NEXT_STATUSES = {
    "preparing": ["shipped"],
    "shipped": ["in_transit", "delivered", "returned"],
    "in_transit": ["delivered", "returned"],
}

ACTION_LABELS = {
    "shipped": "Mark as shipped",
    "in_transit": "Mark in transit",
    "delivered": "Mark as delivered",
    "returned": "Mark as returned",
}

# Orders in these states can still be fulfilled (the procedure checks it too).
_ACTIVE_ORDERS = {"paid", "shipped"}


def _plain(text: str, object_name: str | None = None) -> QLabel:
    """A label that never interprets HTML: buyer and seller text is shown as typed."""
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    if object_name:
        label.setObjectName(object_name)
    return label


class SalesPage(QWidget):
    back_requested = Signal()
    session_expired = Signal()

    def __init__(self, api: ApiClient, parent=None):
        super().__init__(parent)
        self.api = api
        self._request_id = 0
        self._page = 1
        self._pages = 1
        self._busy = False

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
        title = QLabel("My sales")
        title.setObjectName("SectionTitle")
        header.addWidget(title)
        header.addStretch(1)
        self.filter = QComboBox()
        self.filter.addItem("All shipments", None)
        for status, label in STATUS_LABELS.items():
            self.filter.addItem(label, status)
        self.filter.currentIndexChanged.connect(lambda _index: self.load(page=1))
        header.addWidget(self.filter)
        outer.addLayout(header)

        self.status = QLabel()
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)
        outer.addWidget(self.status)

        self.empty = QLabel("No sales here yet. Paid orders of your products will appear here.")
        self.empty.setObjectName("Muted")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.hide()
        outer.addWidget(self.empty)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.rows_host = QWidget()
        self.rows_host.setObjectName("Page")  # theme background, not the system's (dark) default
        self.rows_layout = QVBoxLayout(self.rows_host)
        self.rows_layout.setContentsMargins(0, 0, 8, 0)
        self.rows_layout.setSpacing(10)
        self.rows_layout.addStretch(1)
        self.scroll.setWidget(self.rows_host)
        outer.addWidget(self.scroll, 1)

        pager = QHBoxLayout()
        pager.addStretch(1)
        self.prev_button = QPushButton("Previous")
        self.prev_button.setObjectName("Secondary")
        self.prev_button.clicked.connect(lambda: self.load(page=self._page - 1))
        pager.addWidget(self.prev_button)
        self.page_label = QLabel()
        self.page_label.setObjectName("Muted")
        pager.addWidget(self.page_label)
        self.next_button = QPushButton("Next")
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
        self._busy = False
        self.status.setText(notice or "Loading your sales…")
        self.empty.hide()
        status = self.filter.currentData()
        current_page = self._page
        run_in_background(
            lambda: self.api.get_sales(status=status, page=current_page),
            lambda data: self._on_loaded(request_id, data, notice),
            lambda err: self._on_error(request_id, err),
        )

    def reset(self) -> None:
        """Forget the previous account's sales before another account signs in."""
        self._request_id += 1
        self._clear_rows()
        self._page = self._pages = 1
        self._busy = False
        self.filter.blockSignals(True)
        self.filter.setCurrentIndex(0)
        self.filter.blockSignals(False)
        self.status.clear()
        self.empty.hide()
        self._update_pager()

    def _on_loaded(self, request_id: int, data: dict, notice: str | None) -> None:
        if request_id != self._request_id:
            return
        self._clear_rows()
        self._page = int(data["page"])
        self._pages = int(data["pages"])
        shipments = data["shipments"]
        self.status.setText(notice or (f"{data['total']} shipment(s)" if shipments else ""))
        self.empty.setVisible(not shipments)
        for shipment in shipments:
            self.rows_layout.insertWidget(self.rows_layout.count() - 1, self._make_card(shipment))
        self._update_pager()

    def _on_error(self, request_id: int, err: ApiError) -> None:
        if request_id != self._request_id:
            return
        if err.session_expired:
            self.session_expired.emit()
            return
        self._busy = False
        self.empty.hide()
        self.status.setText(err.message)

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

    # ------------------------------------------------------------ cards

    def _make_card(self, shipment: dict) -> QWidget:
        frame = QFrame()
        frame.setObjectName("Card")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(6)

        top = QHBoxLayout()
        ordered = str(shipment.get("ordered_at") or "")[:10]
        heading = QLabel(f"Order #{int(shipment['order_id'])} · {ordered}")
        heading.setObjectName("FieldLabel")
        top.addWidget(heading)
        top.addStretch(1)
        badge = QLabel(STATUS_LABELS.get(shipment["status"], shipment["status"]))
        badge.setObjectName("Badge")
        top.addWidget(badge)
        layout.addLayout(top)

        layout.addWidget(_plain(f"Ship to: {shipment['shipping_address']}", "Muted"))
        if shipment.get("carrier"):
            layout.addWidget(_plain(
                f"Carrier: {shipment['carrier']} · Tracking: {shipment.get('tracking_number') or '—'}", "Muted"
            ))

        for item in shipment["items"]:
            row = QHBoxLayout()
            row.addWidget(_plain(f"{item['quantity']} × {item['name']}"), 1)
            row.addWidget(QLabel(fmt.money(item["line_total"])))
            layout.addLayout(row)

        total_row = QHBoxLayout()
        total_row.addStretch(1)
        total = QLabel(f"Total: {fmt.money(shipment['total'])}")
        total.setObjectName("FieldLabel")
        total_row.addWidget(total)
        layout.addLayout(total_row)

        if shipment.get("order_status") in _ACTIVE_ORDERS:
            self._add_actions(layout, shipment)
        return frame

    def _add_actions(self, layout: QVBoxLayout, shipment: dict) -> None:
        next_statuses = NEXT_STATUSES.get(shipment["status"], [])
        if not next_statuses:
            return
        shipment_id = int(shipment["id"])

        ship_form = QWidget()
        form = QHBoxLayout(ship_form)
        form.setContentsMargins(0, 0, 0, 0)
        carrier = QLineEdit()
        carrier.setPlaceholderText("Carrier (e.g. DHL)")
        carrier.setMaxLength(50)
        tracking = QLineEdit()
        tracking.setPlaceholderText("Tracking number")
        tracking.setMaxLength(30)
        confirm = QPushButton("Confirm shipment")
        confirm.setObjectName("Primary")
        form.addWidget(carrier, 1)
        form.addWidget(tracking, 1)
        form.addWidget(confirm)
        ship_form.hide()

        error = _plain("", "FieldError")
        error.hide()

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        for status in next_statuses:
            button = QPushButton(ACTION_LABELS[status])
            button.setObjectName("Secondary")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            if status == "shipped":
                button.clicked.connect(lambda _checked=False: ship_form.setVisible(not ship_form.isVisible()))
            else:
                button.clicked.connect(
                    lambda _checked=False, s=status: self._change_status(shipment_id, s, error)
                )
            buttons.addWidget(button)

        confirm.clicked.connect(
            lambda _checked=False: self._ship(shipment_id, carrier.text(), tracking.text(), error)
        )

        layout.addLayout(buttons)
        layout.addWidget(ship_form)
        layout.addWidget(error)

    # ------------------------------------------------------------ actions

    def _ship(self, shipment_id: int, carrier: str, tracking: str, error: QLabel) -> None:
        carrier, tracking = carrier.strip(), tracking.strip()
        if not carrier or not tracking:
            error.setText("Enter the carrier and the tracking number.")
            error.show()
            return
        self._change_status(shipment_id, "shipped", error, carrier=carrier, tracking=tracking)

    def _confirm_return(self) -> bool:
        answer = QMessageBox.question(
            self, "Mark as returned",
            "The items go back to stock and, if the whole order came back, the buyer is refunded. Continue?",
        )
        return answer == QMessageBox.StandardButton.Yes

    def _change_status(self, shipment_id: int, status: str, error: QLabel,
                       carrier: str | None = None, tracking: str | None = None) -> None:
        if self._busy:  # one change at a time: no double submissions
            return
        if status == "returned" and not self._confirm_return():
            return
        self._busy = True
        error.hide()
        self.status.setText("Updating shipment…")
        self.rows_host.setEnabled(False)
        run_in_background(
            lambda: self.api.update_shipment_status(shipment_id, status, carrier=carrier, tracking=tracking),
            self._changed,
            lambda err: self._change_failed(err, error),
        )

    def _changed(self, result: dict) -> None:
        self.rows_host.setEnabled(True)
        notice = f"Shipment updated: {STATUS_LABELS.get(result['status'], result['status'])}."
        if result.get("refunded"):
            notice += " The buyer has been refunded."
        self.load(notice=notice)

    def _change_failed(self, err: ApiError, error: QLabel) -> None:
        self._busy = False
        self.rows_host.setEnabled(True)
        if err.session_expired:
            self.session_expired.emit()
            return
        self.status.clear()
        error.setText(err.message)
        error.show()
