"""Reviews shown under a product: list, pagination and the user's own review form.

The server decides who may review (a delivered purchase); this widget only
shows the form when the server says `can_review`. Review text is written by
other users, so it is always displayed as plain text, never as HTML.
"""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout,
    QWidget,
)

from api_client import ApiClient, ApiError
from ui import format as fmt
from ui.workers import run_in_background

MAX_COMMENT = 1000
RATING_CHOICES = [
    (5, "★★★★★  Excellent"),
    (4, "★★★★☆  Good"),
    (3, "★★★☆☆  Average"),
    (2, "★★☆☆☆  Poor"),
    (1, "★☆☆☆☆  Very poor"),
]


def _stars(rating: int) -> str:
    rating = max(0, min(5, int(rating)))
    return "★" * rating + "☆" * (5 - rating)


def _plain(text: str, object_name: str | None = None) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    if object_name:
        label.setObjectName(object_name)
    return label


class ReviewsSection(QFrame):
    rating_changed = Signal(object, int)   # (average_rating, review_count) after a change
    session_expired = Signal()

    def __init__(self, api: ApiClient, parent=None):
        super().__init__(parent)
        self.api = api
        self.setObjectName("Card")
        self.product_id: int | None = None
        self._request_id = 0
        self._page = 1
        self._pages = 1
        self._my_review: dict | None = None
        self._busy = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(10)

        header = QHBoxLayout()
        title = QLabel("Customer reviews")
        title.setObjectName("SectionTitle")
        header.addWidget(title)
        header.addStretch(1)
        self.write_button = QPushButton("Write a review")
        self.write_button.setObjectName("Secondary")
        self.write_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.write_button.clicked.connect(self._toggle_form)
        self.write_button.hide()
        header.addWidget(self.write_button)
        layout.addLayout(header)

        self.status = QLabel()
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        # ---------- own review form ----------
        self.form = QWidget()
        form = QVBoxLayout(self.form)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(6)
        rating_label = QLabel("Your rating")
        rating_label.setObjectName("FieldLabel")
        form.addWidget(rating_label)
        self.rating_input = QComboBox()
        for value, text in RATING_CHOICES:
            self.rating_input.addItem(text, value)
        form.addWidget(self.rating_input)
        comment_label = QLabel(f"Comment (optional, up to {MAX_COMMENT} characters)")
        comment_label.setObjectName("FieldLabel")
        form.addWidget(comment_label)
        self.comment_input = QPlainTextEdit()
        self.comment_input.setPlaceholderText("What did you like or dislike?")
        self.comment_input.setFixedHeight(90)
        self.comment_input.textChanged.connect(self._update_counter)
        form.addWidget(self.comment_input)
        self.counter = QLabel()
        self.counter.setObjectName("Muted")
        form.addWidget(self.counter)
        self.form_error = _plain("", "FieldError")
        self.form_error.hide()
        form.addWidget(self.form_error)
        buttons = QHBoxLayout()
        self.delete_button = QPushButton("Delete my review")
        self.delete_button.setObjectName("Link")
        self.delete_button.clicked.connect(self._delete)
        buttons.addWidget(self.delete_button)
        buttons.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.setObjectName("Secondary")
        cancel.clicked.connect(lambda: self.form.hide())
        buttons.addWidget(cancel)
        self.save_button = QPushButton("Save review")
        self.save_button.setObjectName("Primary")
        self.save_button.clicked.connect(self._save)
        buttons.addWidget(self.save_button)
        form.addLayout(buttons)
        self.form.hide()
        layout.addWidget(self.form)

        # ---------- list ----------
        self.list_host = QWidget()
        self.list_layout = QVBoxLayout(self.list_host)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(12)
        layout.addWidget(self.list_host)

        pager = QHBoxLayout()
        pager.addStretch(1)
        self.prev_button = QPushButton("Previous")
        self.prev_button.setObjectName("Secondary")
        self.prev_button.clicked.connect(lambda: self._load_page(self._page - 1))
        pager.addWidget(self.prev_button)
        self.page_label = QLabel()
        self.page_label.setObjectName("Muted")
        pager.addWidget(self.page_label)
        self.next_button = QPushButton("Next")
        self.next_button.setObjectName("Secondary")
        self.next_button.clicked.connect(lambda: self._load_page(self._page + 1))
        pager.addWidget(self.next_button)
        pager.addStretch(1)
        self.pager = QWidget()
        self.pager.setLayout(pager)
        self.pager.hide()
        layout.addWidget(self.pager)

    # ------------------------------------------------------------ loading

    def load(self, product_id: int) -> None:
        self.product_id = int(product_id)
        self.form.hide()
        self.write_button.hide()
        self._clear_list()
        self._load_page(1)

    def _load_page(self, page: int, notice: str | None = None) -> None:
        if self.product_id is None:
            return
        self._page = max(1, page)
        self._request_id += 1
        request_id = self._request_id
        product_id, current_page = self.product_id, self._page
        self.status.setText(notice or "Loading reviews…")
        run_in_background(
            lambda: self.api.get_reviews(product_id, page=current_page),
            lambda data: self._on_loaded(request_id, data, notice),
            lambda err: self._on_error(request_id, err),
        )

    def _on_loaded(self, request_id: int, data: dict, notice: str | None) -> None:
        if request_id != self._request_id:
            return
        self._clear_list()
        self._my_review = data.get("my_review")
        self._page, self._pages = int(data["page"]), int(data["pages"])

        if data["reviews"]:
            self.status.setText(notice or f"{data['total']} review(s)")
            for review in data["reviews"]:
                self.list_layout.addWidget(self._make_review(review))
        else:
            self.status.setText(notice or "No reviews yet.")

        self.write_button.setVisible(bool(data["can_review"]))
        self.write_button.setText("Edit your review" if self._my_review else "Write a review")
        self.pager.setVisible(self._pages > 1)
        self.page_label.setText(f"Page {self._page} of {self._pages}")
        self.prev_button.setEnabled(self._page > 1)
        self.next_button.setEnabled(self._page < self._pages)

    def _on_error(self, request_id: int, err: ApiError) -> None:
        if request_id != self._request_id:
            return
        if err.session_expired:
            self.session_expired.emit()
            return
        self.status.setText(f"Reviews unavailable: {err.message}")

    def _clear_list(self) -> None:
        while self.list_layout.count():
            item = self.list_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()

    def _make_review(self, review: dict) -> QWidget:
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        top = QHBoxLayout()
        stars = QLabel(_stars(review["rating"]))
        stars.setObjectName("Rating")
        top.addWidget(stars)
        author = review["author"] + (" (you)" if review.get("is_mine") else "")
        top.addWidget(_plain(author, "FieldLabel"))
        top.addStretch(1)
        top.addWidget(_plain(str(review.get("publication_date") or "")[:10], "Muted"))
        layout.addLayout(top)
        if review.get("comment"):
            layout.addWidget(_plain(review["comment"]))
        return box

    # ------------------------------------------------------------ own review

    def _toggle_form(self) -> None:
        if self.form.isVisible():
            self.form.hide()
            return
        mine = self._my_review or {}
        index = self.rating_input.findData(int(mine.get("rating", 5)))
        self.rating_input.setCurrentIndex(max(0, index))
        self.comment_input.setPlainText(mine.get("comment", ""))
        self.delete_button.setVisible(bool(self._my_review))
        self.form_error.hide()
        self._update_counter()
        self.form.show()

    def _update_counter(self) -> None:
        length = len(self.comment_input.toPlainText().strip())
        self.counter.setText(f"{length} / {MAX_COMMENT}")

    def _show_form_error(self, message: str) -> None:
        self.form_error.setText(message)
        self.form_error.show()

    def _save(self) -> None:
        if self._busy or self.product_id is None:
            return
        comment = self.comment_input.toPlainText().strip()
        if len(comment) > MAX_COMMENT:
            self._show_form_error(f"The comment can have at most {MAX_COMMENT} characters.")
            return
        rating = int(self.rating_input.currentData())
        product_id = self.product_id
        self._set_busy(True)
        run_in_background(
            lambda: self.api.save_review(product_id, rating, comment or None),
            lambda result: self._changed(result, "Your review was saved."),
            self._change_failed,
        )

    def _confirm_delete(self) -> bool:
        answer = QMessageBox.question(self, "Delete review", "Delete your review of this product?")
        return answer == QMessageBox.StandardButton.Yes

    def _delete(self) -> None:
        if self._busy or self.product_id is None or not self._confirm_delete():
            return
        product_id = self.product_id
        self._set_busy(True)
        run_in_background(
            lambda: self.api.delete_review(product_id),
            lambda result: self._changed(result, "Your review was deleted."),
            self._change_failed,
        )

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy  # one change at a time: no double submissions
        self.save_button.setEnabled(not busy)
        self.delete_button.setEnabled(not busy)
        self.form_error.hide()

    def _changed(self, result: dict, notice: str) -> None:
        self._set_busy(False)
        self.form.hide()
        self.rating_changed.emit(result["average_rating"], int(result["review_count"]))
        self._load_page(1, notice=notice)

    def _change_failed(self, err: ApiError) -> None:
        self._set_busy(False)
        if err.session_expired:
            self.session_expired.emit()
            return
        self._show_form_error(err.message)
