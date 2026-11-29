"""Account page: profile, saved addresses and tokenised cards."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from api_client import ApiClient, ApiError
import validation
from ui.widgets import Field, MessageBox
from ui.workers import run_in_background


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.deleteLater()


def _plain_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


class AccountPage(QWidget):
    back_requested = Signal()
    session_expired = Signal()

    def __init__(self, api: ApiClient, parent=None):
        super().__init__(parent)
        self.api = api
        self._addresses: list[dict] = []
        self._editing_address_id: int | None = None
        self.setObjectName("Page")

        outer = QVBoxLayout(self)
        header = QHBoxLayout()
        back = QPushButton("← Back to products")
        back.setObjectName("Link")
        back.clicked.connect(self.back_requested.emit)
        header.addWidget(back)
        title = QLabel("My account")
        title.setObjectName("Title")
        header.addWidget(title)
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
        self.content = QVBoxLayout(content)
        self.content.setSpacing(14)
        self.content.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

        self._build_profile()
        self._build_addresses()
        self._build_cards()

    def _card(self, title: str) -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("Card")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(10)
        heading = QLabel(title)
        heading.setObjectName("SectionTitle")
        layout.addWidget(heading)
        self.content.addWidget(frame)
        return frame, layout

    def _build_profile(self) -> None:
        self.profile_frame, layout = self._card("Profile")
        self.profile_name = Field("Name", max_length=80)
        self.profile_email = Field("Email", max_length=100)
        self.profile_email.input.setReadOnly(True)
        self.profile_phone = Field("Phone", max_length=15, placeholder="Optional")
        layout.addWidget(self.profile_name)
        layout.addWidget(self.profile_email)
        layout.addWidget(self.profile_phone)
        self.store_label = _plain_label("")
        self.store_label.setObjectName("Muted")
        self.store_label.hide()
        layout.addWidget(self.store_label)
        self.profile_save = QPushButton("Save profile")
        self.profile_save.setObjectName("Primary")
        self.profile_save.clicked.connect(self._save_profile)
        layout.addWidget(self.profile_save, 0, Qt.AlignmentFlag.AlignLeft)

    def _build_addresses(self) -> None:
        self.addresses_frame, layout = self._card("Saved addresses")
        self.addresses_host = QVBoxLayout()
        layout.addLayout(self.addresses_host)
        self.add_address_button = QPushButton("Add address")
        self.add_address_button.setObjectName("Secondary")
        self.add_address_button.clicked.connect(self._new_address)
        layout.addWidget(self.add_address_button, 0, Qt.AlignmentFlag.AlignLeft)

        self.address_editor = QFrame()
        editor = QVBoxLayout(self.address_editor)
        self.address_label = Field("Label", max_length=30, placeholder="Home (optional)")
        self.address_line = Field("Address", max_length=255)
        self.address_city = Field("City", max_length=60)
        self.address_postal = Field("Postal code", max_length=10)
        self.address_default = QCheckBox("Use as default address")
        for field in (self.address_label, self.address_line, self.address_city, self.address_postal):
            editor.addWidget(field)
        editor.addWidget(self.address_default)
        buttons = QHBoxLayout()
        self.address_save = QPushButton("Save address")
        self.address_save.setObjectName("Primary")
        self.address_save.clicked.connect(self._save_address)
        cancel = QPushButton("Cancel")
        cancel.setObjectName("Secondary")
        cancel.clicked.connect(self._cancel_address)
        buttons.addWidget(self.address_save)
        buttons.addWidget(cancel)
        buttons.addStretch(1)
        editor.addLayout(buttons)
        self.address_editor.hide()
        layout.addWidget(self.address_editor)

    def _build_cards(self) -> None:
        self.cards_frame, layout = self._card("Saved cards")
        safe = QLabel("Only the card brand, last four digits and expiry are displayed.")
        safe.setObjectName("Muted")
        layout.addWidget(safe)
        self.cards_host = QVBoxLayout()
        layout.addLayout(self.cards_host)
        card_help = QLabel(
            "Demo payments only. Never enter a real card. Use test details: "
            "4111 1111 1111 1111, a future MM/YY expiry, and a 3-digit test CVV."
        )
        card_help.setObjectName("Muted")
        card_help.setWordWrap(True)
        layout.addWidget(card_help)
        self.add_card_button = QPushButton("Add card")
        self.add_card_button.setObjectName("Secondary")
        self.add_card_button.clicked.connect(lambda: self.card_editor.show())
        layout.addWidget(self.add_card_button, 0, Qt.AlignmentFlag.AlignLeft)

        self.card_editor = QFrame()
        editor = QVBoxLayout(self.card_editor)
        self.card_holder = Field("Cardholder name", max_length=60)
        self.card_number = Field("Card number", password=True, max_length=23,
                                 placeholder="1234 5678 9012 3456")
        self.card_expiry = Field("Expiry", max_length=5, placeholder="MM/YY")
        self.card_cvv = Field("CVV", password=True, max_length=4)
        for field in (self.card_holder, self.card_number, self.card_expiry, self.card_cvv):
            editor.addWidget(field)
        buttons = QHBoxLayout()
        self.card_save = QPushButton("Save card")
        self.card_save.setObjectName("Primary")
        self.card_save.clicked.connect(self._save_card)
        cancel = QPushButton("Cancel")
        cancel.setObjectName("Secondary")
        cancel.clicked.connect(self._cancel_card)
        buttons.addWidget(self.card_save)
        buttons.addWidget(cancel)
        buttons.addStretch(1)
        editor.addLayout(buttons)
        self.card_editor.hide()
        layout.addWidget(self.card_editor)

    # ------------------------------------------------------------ loading

    def load(self) -> None:
        self.message.show_message(None)
        self.notice.show_message("Loading account…")
        run_in_background(self._load_all, self._loaded, self._failed)

    def _load_all(self) -> dict:
        return {
            "profile": self.api.get_account(),
            "addresses": self.api.get_addresses(),
            "cards": self.api.get_cards(),
        }

    def _loaded(self, data: dict) -> None:
        self.notice.show_message(None)
        profile = data["profile"]
        self.profile_name.input.setText(profile["name"])
        self.profile_email.input.setText(profile["email"])
        self.profile_phone.input.setText(profile.get("phone") or "")
        seller = profile.get("seller")
        self.store_label.setText(f"Store: {seller['store_name']}" if seller else "")
        self.store_label.setVisible(bool(seller))
        self._addresses = data["addresses"]
        self._render_addresses()
        self._render_cards(data["cards"])

    def _failed(self, err: ApiError) -> None:
        self.notice.show_message(None)
        if err.session_expired:
            self.session_expired.emit()
        else:
            self.message.show_message(err.message)

    # ------------------------------------------------------------ profile

    def _save_profile(self) -> None:
        name_error = validation.name(self.profile_name.text())
        phone_error = validation.phone(self.profile_phone.text())
        self.profile_name.set_error(name_error)
        self.profile_phone.set_error(phone_error)
        if name_error or phone_error:
            return
        self.profile_save.setEnabled(False)
        changes = {"name": self.profile_name.text().strip(),
                   "phone": self.profile_phone.text().strip() or None}
        run_in_background(lambda: self.api.update_account(**changes), self._profile_saved, self._profile_failed)

    def _profile_saved(self, profile: dict) -> None:
        self.profile_save.setEnabled(True)
        self.profile_name.input.setText(profile["name"])
        self.profile_phone.input.setText(profile.get("phone") or "")
        self.notice.show_message("Profile saved.")

    def _profile_failed(self, err: ApiError) -> None:
        self.profile_save.setEnabled(True)
        field = {"name": self.profile_name, "phone": self.profile_phone}.get(err.field or "")
        if field:
            field.set_error(err.message)
        else:
            self._failed(err)

    # ------------------------------------------------------------ addresses

    def _render_addresses(self) -> None:
        _clear_layout(self.addresses_host)
        if not self._addresses:
            empty = QLabel("No saved addresses.")
            empty.setObjectName("Muted")
            self.addresses_host.addWidget(empty)
            return
        for address in self._addresses:
            row = QFrame()
            row.setObjectName("ProductCard")
            line = QHBoxLayout(row)
            prefix = "Default · " if address["is_default"] else ""
            label = f"{address['label']} — " if address.get("label") else ""
            text = (f"{prefix}{label}{address['address_line']}, "
                    f"{address['city']} {address['postal_code']}")
            line.addWidget(_plain_label(text), 1)
            edit = QPushButton("Edit")
            edit.setObjectName("Link")
            edit.clicked.connect(lambda _checked=False, item=address: self._edit_address(item))
            remove = QPushButton("Delete")
            remove.setObjectName("Link")
            remove.clicked.connect(lambda _checked=False, aid=address["id"]: self._delete_address(aid))
            line.addWidget(edit)
            line.addWidget(remove)
            self.addresses_host.addWidget(row)

    def _new_address(self) -> None:
        self._editing_address_id = None
        for field in (self.address_label, self.address_line, self.address_city, self.address_postal):
            field.clear()
        self.address_default.setChecked(False)
        self.address_editor.show()

    def _edit_address(self, address: dict) -> None:
        self._editing_address_id = int(address["id"])
        self.address_label.input.setText(address.get("label") or "")
        self.address_line.input.setText(address["address_line"])
        self.address_city.input.setText(address["city"])
        self.address_postal.input.setText(address["postal_code"])
        self.address_default.setChecked(bool(address["is_default"]))
        self.address_editor.show()

    def _cancel_address(self) -> None:
        self._editing_address_id = None
        self.address_editor.hide()

    def _save_address(self) -> None:
        fields = (
            (self.address_line, validation.required_text(self.address_line.text(), "Address", 255)),
            (self.address_city, validation.required_text(self.address_city.text(), "City", 60)),
            (self.address_postal, validation.required_text(self.address_postal.text(), "Postal code", 10)),
        )
        for field, error in fields:
            field.set_error(error)
        if any(error for _, error in fields):
            return
        data = {
            "label": self.address_label.text().strip() or None,
            "address_line": self.address_line.text().strip(),
            "city": self.address_city.text().strip(),
            "postal_code": self.address_postal.text().strip(),
            "is_default": self.address_default.isChecked(),
        }
        address_id = self._editing_address_id
        self.address_save.setEnabled(False)
        operation = (lambda: self.api.update_address(address_id, **data)) if address_id is not None \
            else (lambda: self.api.add_address(**data))
        run_in_background(operation, self._address_saved, self._address_failed)

    def _address_saved(self, _result: dict) -> None:
        self.address_save.setEnabled(True)
        self.address_editor.hide()
        self.notice.show_message("Address saved.")
        run_in_background(self.api.get_addresses, self._addresses_loaded, self._failed)

    def _addresses_loaded(self, rows: list[dict]) -> None:
        self._addresses = rows
        self._render_addresses()

    def _address_failed(self, err: ApiError) -> None:
        self.address_save.setEnabled(True)
        field = {"label": self.address_label, "address_line": self.address_line,
                 "city": self.address_city, "postal_code": self.address_postal}.get(err.field or "")
        if field:
            field.set_error(err.message)
        else:
            self._failed(err)

    def _delete_address(self, address_id: int) -> None:
        run_in_background(lambda: self.api.delete_address(address_id),
                          lambda _result: self._reload_addresses("Address deleted."), self._failed)

    def _reload_addresses(self, notice: str) -> None:
        self.notice.show_message(notice)
        run_in_background(self.api.get_addresses, self._addresses_loaded, self._failed)

    # ------------------------------------------------------------ cards

    def _render_cards(self, cards: list[dict]) -> None:
        _clear_layout(self.cards_host)
        if not cards:
            empty = QLabel("No saved cards.")
            empty.setObjectName("Muted")
            self.cards_host.addWidget(empty)
            return
        for card in cards:
            row = QFrame()
            row.setObjectName("ProductCard")
            line = QHBoxLayout(row)
            text = f"{card['brand']} •••• {card['last4']} · {card['holder_name']} · expires {card['expiry']}"
            line.addWidget(_plain_label(text), 1)
            remove = QPushButton("Remove")
            remove.setObjectName("Link")
            remove.clicked.connect(lambda _checked=False, cid=card["id"]: self._delete_card(cid))
            line.addWidget(remove)
            self.cards_host.addWidget(row)

    def _cancel_card(self) -> None:
        for field in (self.card_holder, self.card_number, self.card_expiry, self.card_cvv):
            field.clear()
        self.card_editor.hide()

    def _save_card(self) -> None:
        number = validation.normalize_card_number(self.card_number.text())
        expiry = validation.normalize_expiry(self.card_expiry.text())
        fields = (
            (self.card_holder, validation.required_text(self.card_holder.text(), "Cardholder name", 60)),
            (self.card_number, validation.card_number(number)),
            (self.card_expiry, validation.expiry(expiry)),
            (self.card_cvv, validation.cvv(self.card_cvv.text())),
        )
        for field, error in fields:
            field.set_error(error)
        if any(error for _, error in fields):
            return
        details = {
            "holder_name": self.card_holder.text().strip(),
            "number": number,
            "expiry": expiry,
            "cvv": self.card_cvv.text(),
        }
        self.card_number.clear()
        self.card_cvv.clear()
        self.card_save.setEnabled(False)
        run_in_background(lambda: self.api.add_card(**details), self._card_saved, self._card_failed)

    def _card_saved(self, _result: dict) -> None:
        self.card_save.setEnabled(True)
        self.card_holder.clear()
        self.card_expiry.clear()
        self.card_editor.hide()
        self.notice.show_message("Card saved.")
        run_in_background(self.api.get_cards, self._render_cards, self._failed)

    def _card_failed(self, err: ApiError) -> None:
        self.card_save.setEnabled(True)
        field = {"holder_name": self.card_holder, "number": self.card_number,
                 "expiry": self.card_expiry, "cvv": self.card_cvv}.get(err.field or "")
        if field:
            field.set_error(err.message)
        else:
            self._failed(err)

    def _delete_card(self, card_id: int) -> None:
        run_in_background(lambda: self.api.delete_card(card_id),
                          lambda _result: self._reload_cards(), self._failed)

    def _reload_cards(self) -> None:
        self.notice.show_message("Card removed.")
        run_in_background(self.api.get_cards, self._render_cards, self._failed)
