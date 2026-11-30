"""The main screen after signing in: top bar, category tree and catalog pages."""

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QStackedWidget, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from api_client import ApiClient, ApiError
from session import User
from ui.image_loader import ImageLoader
from ui.views.account_page import AccountPage
from ui.views.cart_page import CartPage
from ui.views.orders_page import OrdersPage
from ui.views.product_detail import ProductDetailPage
from ui.views.product_list import ProductListPage
from ui.views.sales_page import SalesPage
from ui.views.seller_product_form import SellerProductForm
from ui.views.seller_products_page import SellerProductsPage
from ui.workers import run_in_background

ALL_PRODUCTS = "All products"


class ShellView(QWidget):
    logout_requested = Signal()
    session_expired = Signal()

    def __init__(self, api: ApiClient, parent=None):
        super().__init__(parent)
        self.api = api
        self.images = ImageLoader(api, self)
        self.setObjectName("Page")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 14, 20, 16)
        outer.setSpacing(14)

        # ---------- top bar ----------
        bar = QHBoxLayout()
        bar.setSpacing(10)
        brand = QLabel("Marketplace")
        brand.setObjectName("Title")
        bar.addWidget(brand)
        bar.addSpacing(16)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search products…")
        self.search.setMaxLength(100)
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(260)
        self.search.returnPressed.connect(self._on_search)
        bar.addWidget(self.search, 1)
        search_btn = QPushButton("Search")
        search_btn.setObjectName("Primary")
        search_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        search_btn.clicked.connect(self._on_search)
        bar.addWidget(search_btn)
        bar.addSpacing(16)
        self.badge = QLabel()
        self.badge.setObjectName("Badge")
        bar.addWidget(self.badge)
        self.account_button = QPushButton("My account")
        self.account_button.setObjectName("Secondary")
        self.account_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.account_button.clicked.connect(self._open_account)
        bar.addWidget(self.account_button)
        self.orders_button = QPushButton("My orders")
        self.orders_button.setObjectName("Secondary")
        self.orders_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.orders_button.clicked.connect(self._open_orders)
        bar.addWidget(self.orders_button)
        self.cart_button = QPushButton("Cart (0)")
        self.cart_button.setObjectName("Secondary")
        self.cart_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cart_button.clicked.connect(self._open_cart)
        bar.addWidget(self.cart_button)
        self.cart_feedback = QLabel()
        self.cart_feedback.setObjectName("Muted")
        self.cart_feedback.hide()
        bar.addWidget(self.cart_feedback)
        self.payment_toast = QLabel(self)
        self.payment_toast.setObjectName("PaymentToast")
        self.payment_toast.setStyleSheet(
            "background:#e8f5ec;color:#1e5631;border:1px solid #b9dfc4;"
            "border-radius:8px;padding:10px 16px;font-weight:600;"
        )
        self.payment_toast.hide()
        self.sales_button = QPushButton("My sales")
        self.sales_button.setObjectName("Secondary")
        self.sales_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sales_button.clicked.connect(self._open_sales)
        self.sales_button.hide()  # shown only to sellers in start()
        bar.addWidget(self.sales_button)
        self.store_button = QPushButton("My store")
        self.store_button.setObjectName("Secondary")
        self.store_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.store_button.clicked.connect(self._open_store)
        self.store_button.hide()  # shown only to sellers in start()
        bar.addWidget(self.store_button)
        self._cart_quantity = 0
        self.user_label = QLabel()
        self.user_label.setObjectName("Muted")
        bar.addWidget(self.user_label)
        logout = QPushButton("Log out")
        logout.setObjectName("Secondary")
        logout.setCursor(Qt.CursorShape.PointingHandCursor)
        logout.clicked.connect(self.logout_requested.emit)
        bar.addWidget(logout)
        outer.addLayout(bar)

        # ---------- body: categories | pages ----------
        body = QHBoxLayout()
        body.setSpacing(18)

        side = QVBoxLayout()
        side.setSpacing(6)
        cat_title = QLabel("Categories")
        cat_title.setObjectName("FieldLabel")
        side.addWidget(cat_title)
        self.tree = QTreeWidget()
        self.tree.setObjectName("CategoryTree")
        self.tree.setHeaderHidden(True)
        self.tree.setFixedWidth(210)
        self.tree.itemClicked.connect(self._on_category)
        side.addWidget(self.tree, 1)
        self.categories_status = QLabel()
        self.categories_status.setObjectName("Muted")
        self.categories_status.setWordWrap(True)
        self.categories_status.hide()
        side.addWidget(self.categories_status)
        body.addLayout(side)

        self.pages = QStackedWidget()
        self.list_page = ProductListPage(api, self.images)
        self.detail_page = ProductDetailPage(api, self.images)
        self.cart_page = CartPage(api)
        self.account_page = AccountPage(api)
        self.orders_page = OrdersPage(api, self.images)
        self.pages.addWidget(self.list_page)
        self.pages.addWidget(self.detail_page)
        self.pages.addWidget(self.cart_page)
        self.pages.addWidget(self.account_page)
        self.pages.addWidget(self.orders_page)
        self.sales_page = SalesPage(api)
        self.pages.addWidget(self.sales_page)
        self.seller_products_page = SellerProductsPage(api, self.images)
        self.seller_product_form = SellerProductForm(api, self.images)
        self.pages.addWidget(self.seller_products_page)
        self.pages.addWidget(self.seller_product_form)
        body.addWidget(self.pages, 1)
        outer.addLayout(body, 1)

        self.list_page.product_selected.connect(self._open_product)
        self.list_page.add_to_cart.connect(self._add_to_cart)
        self.detail_page.back_requested.connect(lambda: self.pages.setCurrentWidget(self.list_page))
        self.detail_page.add_to_cart.connect(self._add_to_cart)
        self.cart_page.continue_shopping.connect(lambda: self.pages.setCurrentWidget(self.list_page))
        self.cart_page.cart_loaded.connect(self._cart_loaded)
        self.cart_page.checkout_completed.connect(self._checkout_completed)
        self.account_page.back_requested.connect(lambda: self.pages.setCurrentWidget(self.list_page))
        self.orders_page.back_requested.connect(lambda: self.pages.setCurrentWidget(self.list_page))
        self.list_page.session_expired.connect(self.session_expired.emit)
        self.detail_page.session_expired.connect(self.session_expired.emit)
        self.cart_page.session_expired.connect(self.session_expired.emit)
        self.account_page.session_expired.connect(self.session_expired.emit)
        self.orders_page.session_expired.connect(self.session_expired.emit)
        self.sales_page.back_requested.connect(lambda: self.pages.setCurrentWidget(self.list_page))
        self.sales_page.session_expired.connect(self.session_expired.emit)
        self.seller_products_page.back_requested.connect(lambda: self.pages.setCurrentWidget(self.list_page))
        self.seller_products_page.new_requested.connect(self._new_seller_product)
        self.seller_products_page.edit_requested.connect(self._edit_seller_product)
        self.seller_products_page.session_expired.connect(self.session_expired.emit)
        self.seller_product_form.back_requested.connect(
            lambda: self.pages.setCurrentWidget(self.seller_products_page))
        self.seller_product_form.saved.connect(lambda: self.seller_products_page.load())
        self.seller_product_form.session_expired.connect(self.session_expired.emit)

    # ------------------------------------------------------------ public

    def start(self, user: User) -> None:
        self.badge.setText("Seller" if user.is_seller else "Buyer")
        self.user_label.setText(user.email)
        self.search.clear()
        self.pages.setCurrentWidget(self.list_page)
        self.cart_page.reset()
        self.orders_page.reset()
        self.sales_page.reset()
        self.sales_button.setVisible(user.is_seller)
        self.seller_products_page.reset()
        self.store_button.setVisible(user.is_seller)
        self._cart_quantity = 0
        self.cart_button.setText("Cart (0)")
        self._load_categories()
        self.list_page.show_results(query="", category_id=None, category_name=ALL_PRODUCTS)
        run_in_background(self.api.get_cart, self._cart_loaded, self._cart_load_failed)

    def _cart_loaded(self, data: dict) -> None:
        self._cart_quantity = int(data["total_quantity"])
        self.cart_button.setText(f"Cart ({self._cart_quantity})")

    def _cart_load_failed(self, err: ApiError) -> None:
        if err.session_expired:
            self.session_expired.emit()

    def _checkout_completed(self, result: dict) -> None:
        self._cart_loaded({"total_quantity": 0})
        self.payment_toast.setText(f"Payment completed successfully · Order #{result['order_id']}")
        self.payment_toast.adjustSize()
        self._position_payment_toast()
        self.payment_toast.show()
        self.payment_toast.raise_()
        QTimer.singleShot(4000, self.payment_toast.hide)

    def _position_payment_toast(self) -> None:
        self.payment_toast.move(
            max(12, self.width() - self.payment_toast.width() - 28),
            max(12, self.height() - self.payment_toast.height() - 24),
        )

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "payment_toast") and self.payment_toast.isVisible():
            self._position_payment_toast()

    def _open_cart(self) -> None:
        self.pages.setCurrentWidget(self.cart_page)
        self.cart_page.load()

    def _open_account(self) -> None:
        self.pages.setCurrentWidget(self.account_page)
        self.account_page.load()

    def _open_orders(self) -> None:
        self.pages.setCurrentWidget(self.orders_page)
        self.orders_page.load(page=1)

    def _open_sales(self) -> None:
        self.pages.setCurrentWidget(self.sales_page)
        self.sales_page.load(page=1)

    def _open_store(self) -> None:
        self.pages.setCurrentWidget(self.seller_products_page)
        self.seller_products_page.load(page=1)

    def _new_seller_product(self) -> None:
        self.pages.setCurrentWidget(self.seller_product_form)
        self.seller_product_form.open_new()

    def _edit_seller_product(self, product: dict) -> None:
        self.pages.setCurrentWidget(self.seller_product_form)
        self.seller_product_form.open_edit(product)

    def _add_to_cart(self, product_id: int) -> None:
        self.cart_feedback.setText("Adding…")
        self.cart_feedback.show()
        run_in_background(
            lambda: self.api.add_to_cart(product_id),
            self._cart_add_succeeded,
            self._cart_add_failed,
        )

    def _cart_add_succeeded(self, _result: dict) -> None:
        self._cart_quantity += 1
        self.cart_button.setText(f"Cart ({self._cart_quantity})")
        self.cart_feedback.setText("Added 1 to cart")
        QTimer.singleShot(3000, self.cart_feedback.hide)
        if self.pages.currentWidget() is self.cart_page:
            self.cart_page.load()

    def _cart_add_failed(self, err: ApiError) -> None:
        if err.session_expired:
            self.session_expired.emit()
            return
        self.cart_feedback.setText(err.message)
        QTimer.singleShot(5000, self.cart_feedback.hide)

    # ------------------------------------------------------------ categories

    def _load_categories(self) -> None:
        self.tree.clear()
        self.categories_status.setText("Loading categories…")
        self.categories_status.show()
        run_in_background(self.api.get_categories, self._fill_tree, self._categories_failed)

    def _fill_tree(self, categories: list[dict]) -> None:
        self.categories_status.hide()
        self.tree.clear()
        root = QTreeWidgetItem([ALL_PRODUCTS])
        root.setData(0, Qt.ItemDataRole.UserRole, None)
        self.tree.addTopLevelItem(root)

        items: dict[int, QTreeWidgetItem] = {}
        for c in categories:
            item = QTreeWidgetItem([c["name"]])
            item.setData(0, Qt.ItemDataRole.UserRole, c["id"])
            items[c["id"]] = item
        for c in categories:
            parent = items.get(c["parent_category_id"]) if c["parent_category_id"] else None
            if parent is not None:
                parent.addChild(items[c["id"]])
            else:
                self.tree.addTopLevelItem(items[c["id"]])
        self.tree.setCurrentItem(root)

    def _categories_failed(self, err: ApiError) -> None:
        if err.session_expired:
            self.session_expired.emit()
            return
        self.categories_status.setText(f"Categories unavailable: {err.message}")
        self.categories_status.show()

    def _on_category(self, item: QTreeWidgetItem, _column: int) -> None:
        self.pages.setCurrentWidget(self.list_page)
        self.list_page.show_results(category_id=item.data(0, Qt.ItemDataRole.UserRole),
                                    category_name=item.text(0))

    # ------------------------------------------------------------ search / detail

    def _on_search(self) -> None:
        self.pages.setCurrentWidget(self.list_page)
        self.list_page.show_results(query=self.search.text().strip())

    def _open_product(self, product_id: int) -> None:
        self.pages.setCurrentWidget(self.detail_page)
        self.detail_page.load(product_id)
