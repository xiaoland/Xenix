"""Consumer wallet, order projections and sign-in methods, over the generated API."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from uuid import uuid4

from PySide6.QtCore import QEvent, QSize, Qt, QTimer
from PySide6.QtGui import QCursor, QKeySequence, QShortcut
from PySide6.QtNetwork import QNetworkReply
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QToolTip, QVBoxLayout, QWidget,
)

from ..consumer import ConsumerSession
from ..consumer_api import models
from ..consumer_api import operations as api
from .consumer_account_widgets import (
    _credits, _time, detailed,
    listing,
    DEVICES, ENTRIES, METHODS, ORDERS, SECURITY, STORE, USAGE, VALIDITY, WALLET,
    _button, _center, _label, _price,
)
from .consumer_account_ledger import render_entries, render_usage, render_validity, render_wallet
from .consumer_account_security import render_devices, render_methods, render_security
from .consumer_account_shop import (
    Channel, _order_id, credits_label, render_checkout, render_orders, render_payment_code, render_receipt, render_store,
)
from .consumer_auth import ConsumerAuth, ReauthScope, account_error
from .consumer_notices import support_link
from .design import apply_theme, separator, style_text
from .dialogs import confirm_action
from .icons import icon, wechat_icon
from .motion import reveal
from .semantic_identity import identify

class ConsumerAccountButton(QPushButton):
    """Keep account identity out of the shared workbench title bar."""

    def __init__(self, session: ConsumerSession, open_account: Callable[[QWidget], None]) -> None:
        super().__init__()
        identify(self, "workbench.account")
        self._session = session
        self._account_id: str | None = None
        self._available: float | None = None
        self._wallet_reply: QNetworkReply | None = None
        self._wallet_stale = False
        self._balance = QLabel(self)
        identify(self._balance, "workbench.account.balance")
        style_text(self._balance, "caption")
        self._balance.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 10, 0)
        row.addStretch()
        row.addWidget(self._balance)
        self.clicked.connect(lambda: self._open(open_account))
        session.changed.connect(self._refresh)
        session.wallet_updated.connect(self._show_available)
        self._refresh()

    def show_conversation_usage(self, conversation_id: str, label: QLabel) -> None:
        """Read the account total only when Qt requests a tooltip, never for each rendered message."""
        if not self._session.active:
            return

        def show(text: str) -> None:
            pos = QCursor.pos()
            if QApplication.widgetAt(pos) is label:
                QToolTip.showText(pos, text, label)

        def received(summary: models.ConversationUsageResponse) -> None:
            if summary.since is None:
                show(self.tr("No linked charges for this conversation."))
                return
            text = self.tr("Total spent in this conversation: {credits} credits").format(
                credits=_credits(summary.charged, full=True),
            )
            text += "\n" + self.tr("Tracked since {date}").format(date=_time(summary.since))
            if summary.pending:
                text += "\n" + self.tr("Some requests are still settling.")
            show(text)

        self._session.send(
            api.get_conversation_usage(id=conversation_id), received,
            lambda _code: show(self.tr("Could not load conversation spending.")),
        )

    def refresh_balance(self) -> None:
        """Read the wallet again; a request already on its way is followed by one more."""
        if self._session.active is None:
            return
        if self._wallet_reply is not None:
            self._wallet_stale = True
            return
        self._wallet_stale = False
        # One read after a turn updates both the balance and the ranked model list.
        if self._session.active.account.chatModelOptions:
            self._wallet_reply = self._session.send(api.get_me(), self._wallet_received, self._wallet_failed)
        else:
            self._wallet_reply = self._session.send(api.get_wallet(), self._wallet_received, self._wallet_failed)

    def _open(self, open_account: Callable[[QWidget], None]) -> None:
        open_account(self.window())
        self.refresh_balance()

    def _show_available(self, available: float) -> None:
        # A sidebar read started before the dialog refreshed must not undo the new balance.
        if self._wallet_reply is not None:
            self._wallet_stale = True
        self._available = available
        self._render_balance()

    def _wallet_received(self, wallet: models.WalletResponse | models.MeResponse) -> None:
        self._wallet_reply = None
        if self._wallet_stale:
            self.refresh_balance()
        elif self._session.active is not None:
            if isinstance(wallet, models.MeResponse):
                self._session.update_profile(wallet)
                self._show_available(wallet.credits)
            else:
                self._show_available(wallet.available)

    def _wallet_failed(self, _message: str) -> None:
        # The account window reports wallet problems; the sidebar keeps the last known balance.
        self._wallet_reply = None
        if self._wallet_stale:
            self.refresh_balance()

    def _render_balance(self) -> None:
        shown = self._session.active is not None and self._available is not None
        self._balance.setVisible(shown)
        if shown and self._available is not None:
            self._balance.setText(self.tr("{credits} credits").format(credits=_credits(self._available)))

    def _refresh(self) -> None:
        active = self._session.active
        self.setIcon(icon("ph.user-circle-fill" if active else "ph.user-circle"))
        if self._session.restoring:
            self.setText(self.tr("Signing in…"))
        elif active:
            self.setText(self.tr("My account"))
        else:
            self.setText(self.tr("Sign in"))
        account_id = active.account.id if active else None
        if account_id != self._account_id:
            if self._wallet_reply is not None:
                self._wallet_reply.abort()
                self._wallet_reply = None
            self._account_id = account_id
            self._available = None
            self.refresh_balance()
        self._render_balance()

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self._refresh()
        super().changeEvent(event)


class ConsumerAccountDialog(QDialog):
    def __init__(self, session: ConsumerSession, parent: QWidget) -> None:
        super().__init__(parent)
        self.session = session
        self._reply: QNetworkReply | None = None
        self._poll = QTimer(self)
        self._poll.setSingleShot(True)
        self._poll.timeout.connect(self._refresh_order)
        self._expiry = QTimer(self)
        self._expiry.setSingleShot(True)
        self._expiry.timeout.connect(self._render)
        self._reset_data()
        apply_theme(self)
        self.layout_box = QVBoxLayout(self)
        self.layout_box.setContentsMargins(20, 14, 20, 14)
        self.layout_box.setSpacing(14)
        self.auth = ConsumerAuth(session, self._return_to_account, self)
        self.layout_box.addWidget(self.auth, 1, Qt.AlignmentFlag.AlignCenter)
        self.account = QWidget()
        self.layout_box.addWidget(self.account)
        body = QVBoxLayout(self.account)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(6)
        self.profile = identify(_button("", partial(self._open, SECURITY), "quiet"), "account.security")
        self.profile.setIcon(icon("ph.user-circle"))
        self.back = identify(_button("", self._back, "quiet"), "account.back")
        self.back.setIcon(icon("ph.arrow-left"))
        self.payment_mark = QLabel()
        self.payment_mark.setPixmap(wechat_icon(payment=True).pixmap(QSize(23, 23), self.devicePixelRatioF()))
        self.heading = _label("", "heading")
        header = QHBoxLayout()
        header.setSpacing(4)
        header.addWidget(self.profile)
        header.addWidget(self.back)
        header.addWidget(self.payment_mark)
        header.addWidget(self.heading)
        header.addStretch()
        self.precision = identify(_button("", self._render, "quiet"), "account.credit-precision")
        self.precision.setCheckable(True)
        header.addWidget(self.precision)
        body.addLayout(header)
        self.view = QScrollArea()
        self.view.setWidgetResizable(True)
        self.view.setFrameShape(QFrame.Shape.NoFrame)
        body.addWidget(self.view, 1)
        self.message = identify(_label("", "caption"), "account.status")
        self.refresh = identify(_button("", self._reload, "quiet"), "account.refresh")
        status = QHBoxLayout()
        status.addWidget(self.message, 1)
        status.addWidget(self.refresh)
        body.addLayout(status)
        self.support = identify(_label("", "caption"), "account.support")
        self.support.setTextFormat(Qt.TextFormat.RichText)
        self.support.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.support.setOpenExternalLinks(True)
        self.layout_box.addWidget(self.support, 0, Qt.AlignmentFlag.AlignCenter)
        QShortcut(QKeySequence.StandardKey.Refresh, self.account, self._reload)
        self.resize(504, 542)
        self.session.changed.connect(self._account_changed)
        self.retranslate_ui()
        self._account_changed()

    def _reset_data(self) -> None:
        self.wallet: models.WalletResponse | None = None
        self.quotes: list[models.QuoteResponse] = []
        self.entries: list[models.WalletEntry] = []
        self.orders: list[models.OrderResponse] = []
        self.order: models.OrderResponse | None = None
        self.selection: models.QuoteResponse | None = None
        self.method: Channel = "jinshuju"
        self.usage: list[models.AiRequestResponse] = []
        self.identities: list[models.IdentityResponse] = []
        self.sessions: list[models.Session] = []
        self.page = WALLET
        self.loaded: int | None = None
        self._displayed: tuple[int, str | None] | None = None
        self.next_cursor: str | None = None

    def _account_changed(self) -> None:
        self._cancel()
        self.auth.stop()
        self._reset_data()
        self.support.setText(support_link(self.session.device[:16]))
        self._clear_view()
        self.precision.setChecked(False)
        self.profile.setText("")
        self.profile.setToolTip("")
        self._message("")
        if self.session.active:
            self._return_to_account()
        else:
            self.account.hide()
            self.auth.start()
            self.auth.show()

    def _clear_view(self) -> None:
        if old := self.view.takeWidget():
            old.hide()
            old.deleteLater()

    def _return_to_account(self) -> None:
        self.auth.stop()
        self.auth.hide()
        self.account.show()
        self._reload()
        self.account.setFocus()

    def _cancel(self, *, keep_expiry: bool = False) -> None:
        self._poll.stop()
        if not keep_expiry:
            self._expiry.stop()
        if self._reply:
            self._reply.abort()
            self._reply = None
        self.refresh.setEnabled(True)

    def done(self, result: int) -> None:
        self._cancel()
        self.auth.stop()
        self.session.changed.disconnect(self._account_changed)
        super().done(result)

    def retranslate_ui(self) -> None:
        self.setWindowTitle(self.tr("Xenix account"))
        self.refresh.setText(self.tr("Refresh"))
        self.back.setAccessibleName(self.tr("Back"))
        self.profile.setAccessibleName(self.tr("Account and security"))
        self._render()

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)

    def _message(self, text: str, *, retry: bool = False) -> None:
        self.message.setText(text)
        self.message.setVisible(bool(text))
        self.refresh.setVisible(retry)

    def _open(self, page: int) -> None:
        self._cancel()
        self.order = None
        self.selection = None
        self.page = page
        self.loaded = None
        self.next_cursor = None
        self._message("")
        self._reload()
        self.account.setFocus()

    def _back(self) -> None:
        if self.order:
            self._open(ORDERS if self.page == ORDERS else STORE)
        elif self.selection:
            self.selection = None
            self._message("")
            self._render()
        elif self.page in (METHODS, DEVICES):
            self._open(SECURITY)
        elif self.page == ENTRIES:
            self._open(USAGE)
        else:
            self._open(WALLET)

    def _request[T](
        self, operation: api.Request[T], apply: Callable[[T], None], *, silent: bool = False,
    ) -> None:
        if self._reply:
            return
        self.refresh.setEnabled(False)
        if not silent:
            self._message(self.tr("Loading…"))
            self.view.setEnabled(False)

        def complete() -> None:
            self._reply = None
            self.refresh.setEnabled(True)
            self.view.setEnabled(True)
            self._message(account_error(self.session.notice))

        def success(value: T) -> None:
            complete()
            apply(value)

        def failure(code: str) -> None:
            complete()
            if self.order and self.order.status in ("pending_payment", "closing", "paid", "refund_pending"):
                if code in ("offline", "service_unavailable"):
                    self._poll.start(10000)
            if code == "quote_changed":
                self.selection = None
                self.quotes.clear()
                self.loaded = None
            if self.page == STORE:
                self._render()
            self._message(account_error(code), retry=True)

        self._reply = self.session.send(operation, success, failure)

    def _reload(self) -> None:
        if self._reply:
            return
        self._poll.stop()
        if self.page == SECURITY:
            self.loaded = SECURITY
        self._render()
        if self.order:
            self._refresh_order()
        elif self.page in (WALLET, VALIDITY):
            self._refresh_balance()
        elif self.page == STORE:
            self.selection = None
            self._request(api.get_catalog(), self._catalog)
        elif self.page in (METHODS, DEVICES):
            self._request(api.list_identities(), self._methods)
        elif self.page != SECURITY:
            self._page()

    def _refresh_balance(self) -> None:
        def account(me: models.MeResponse) -> None:
            active = self.session.active
            if not active or active.account.id != me.id:
                self.session.clear("session_invalid")
                return
            self.session.update_profile(me)
            self._request(api.get_wallet(), wallet)

        def wallet(result: models.WalletResponse) -> None:
            self.wallet = result
            self.session.wallet_updated.emit(result.available)
            if self.page in (WALLET, VALIDITY):
                self.loaded = self.page
            self._render()

        self._request(api.get_me(), account)

    def _catalog(self, result: models.CatalogResponse) -> None:
        self.quotes = result.items
        self.loaded = STORE
        self._render()

    def _methods(self, result: models.IdentitiesResponse) -> None:
        self.identities = result.identities
        if self.page == DEVICES:
            self._request(api.list_sessions(), self._devices)
        else:
            self.loaded = METHODS
            self._render()

    def _devices(self, result: models.SessionsResponse) -> None:
        self.sessions = result.sessions
        self.loaded = DEVICES
        self._render()

    def _page(self, cursor: str | None = None) -> None:
        offset = self.view.verticalScrollBar().value()

        def received(result: models.UsageResponse | models.EntriesResponse | models.OrdersResponse) -> None:
            if isinstance(result, models.UsageResponse):
                self.usage = (self.usage if cursor else []) + result.items
            elif isinstance(result, models.EntriesResponse):
                self.entries = (self.entries if cursor else []) + result.items
            else:
                self.orders = (self.orders if cursor else []) + result.items
            self.next_cursor = result.nextCursor
            self.loaded = self.page
            self._render()
            if cursor:
                self.view.verticalScrollBar().setValue(offset)

        if self.page == ENTRIES:
            self._request(api.list_entries(cursor=cursor), received)
        elif self.page == USAGE:
            self._request(api.list_usage(cursor=cursor), received)
        else:
            self._request(api.list_orders(cursor=cursor), received)

    def _render(self) -> None:
        self.support.setText(support_link(self.order.id if self.order else self.session.device[:16]))
        active = self.session.active
        if not active:
            return
        me = active.account
        home = self.page == WALLET
        self.profile.setVisible(home)
        self.precision.setVisible(self.page in (WALLET, VALIDITY, USAGE, ENTRIES))
        self.precision.setText(self.tr("Round to two decimals") if self.precision.isChecked() else self.tr("Show all decimals"))
        purchase_complete = self.page == STORE and self.order is not None and self.order.status == "fulfilled"
        self.back.setVisible(not home and not purchase_complete)
        self.heading.setVisible(not home and not purchase_complete)
        self.payment_mark.setVisible(
            self.order is not None and self.order.status == "pending_payment" and self.order.quote.channels == ["wechat"]
        )
        name = me.email or detailed(self.tr("Xenix account"), me.id[:8])
        self.profile.setText(self.profile.fontMetrics().elidedText(name, Qt.TextElideMode.ElideMiddle, 280) + "  ›")
        self.profile.setToolTip(listing(name, self.tr("Account and security")))
        titles = {
            WALLET: "", STORE: self.tr("Credit store"), ORDERS: self.tr("Orders"), USAGE: self.tr("Usage"),
            SECURITY: self.tr("Account and security"), METHODS: self.tr("Sign-in methods"),
            DEVICES: self.tr("Signed-in sessions"), ENTRIES: self.tr("Credit history"),
            VALIDITY: self.tr("Credit validity"),
        }
        self.heading.setText(titles[self.page])
        view = QWidget()
        layout = QVBoxLayout(view)
        layout.setSpacing(8)
        layout.setContentsMargins(4, 4, 4, 2)
        if self.order:
            self._render_order(layout, self.order, purchase_complete)
        elif self.selection:
            self.heading.setText(self.tr("Checkout"))
            render_checkout(layout, self.selection, self.method, self._select_method, self._buy,
                            (self.selection.quoteId, self.method) in self.session.checkout_keys)
        elif self.loaded == self.page:
            self._render_loaded_page(layout, me)
            if self.next_cursor:
                more = _button(self.tr("Load more"), partial(self._page, self.next_cursor), "quiet")
                layout.addWidget(identify(more, "account.more"))
            if self.page == USAGE:
                history = _button(self.tr("Credit history"), partial(self._open, ENTRIES), "quiet")
                layout.addWidget(identify(history, "account.history"))
            if not home:
                layout.addStretch()
        self._clear_view()
        self.view.setWidget(view)
        self.view.setEnabled(self._reply is None)
        # Do not replay the entrance for pagination, balance updates or order polling.
        if self.loaded == self.page or self.order:
            displayed = (self.page, self.order.status if self.order else "checkout" if self.selection else None)
            if displayed != self._displayed:
                self._displayed = displayed
                reveal(self.view.viewport())

    def _render_loaded_page(self, layout: QVBoxLayout, me: models.MeResponse) -> None:
        full = self.precision.isChecked()
        if self.page == WALLET and self.wallet:
            render_wallet(layout, me, self.wallet, self._open, full=full)
        elif self.page == VALIDITY and self.wallet:
            render_validity(layout, self.wallet, full=full)
        elif self.page == STORE:
            render_store(layout, self.quotes, self.wallet, self._choose)
        elif self.page == ORDERS:
            render_orders(layout, self.orders, self._open_order)
        elif self.page == USAGE:
            render_usage(layout, self.usage, self.next_cursor, full=full)
        elif self.page == ENTRIES:
            render_entries(layout, me, self.wallet, self.entries, full=full)
        elif self.page == SECURITY:
            render_security(layout, self._open, self._sign_out)
        elif self.page == METHODS:
            render_methods(layout, self.identities, me.id, self.devicePixelRatioF(), self._verify, self._bind)
        elif self.page == DEVICES:
            render_devices(layout, self.sessions, self._verify)

    def _choose(self, quote: models.QuoteResponse) -> None:
        self.selection = quote
        self.method = quote.channels[0]
        self._render()

    def _select_method(self, channel: Channel) -> None:
        if self.selection and channel in self.selection.channels and self.method != channel:
            self.method = channel
            self._render()

    def _buy(self) -> None:
        quote = self.selection
        if quote is None or self._reply:
            return
        channel = self.method
        key = self.session.checkout_keys.setdefault((quote.quoteId, channel), str(uuid4()))

        def created(order: models.OrderResponse) -> None:
            if order.quote != quote.model_copy(update={"channels": [channel]}):
                self._message(account_error("invalid_response"), retry=True)
                return
            self.selection = None
            self._order_received(order)

        self._request(api.create_order(
            body={"quoteId": quote.quoteId, "channel": channel}, idempotency_key=key,
        ), created)

    def _open_order(self, order_id: str) -> None:
        self._request(api.get_order(id=order_id), self._order_received)

    def _order_received(self, order: models.OrderResponse) -> None:
        previous = self.order
        if len(order.quote.channels) != 1 or (previous and (previous.id != order.id or previous.quote != order.quote)):
            self._message(account_error("invalid_response"), retry=True)
            return
        self._poll.stop()
        self.order = order
        if order.status in ("closed", "fulfilled", "refunded"):
            self.session.checkout_keys.pop((order.quote.quoteId, order.quote.channels[0]), None)
        else:
            self._poll.start(3000)
        refresh_wallet = order.status in ("fulfilled", "refunded", "refund_pending") and (previous != order or self.wallet is None)
        if refresh_wallet:
            self.wallet = None
        if previous != order or (order.status == "pending_payment" and not self._expiry.isActive()):
            self._expiry.stop()
            self._render()
        if refresh_wallet:
            self._refresh_balance()

    def _refresh_order(self) -> None:
        if self._reply:
            self._poll.start(3000)
        elif self.order:
            self._request(api.get_order(id=self.order.id), self._order_received, silent=True)

    def _close_order(self) -> None:
        order = self.order
        if not order:
            return
        self._cancel(keep_expiry=True)
        if confirm_action(
            self, self.tr("Cancel this order?"),
            self.tr("Closing this order cannot cancel a Jinshuju payment. Do not pay again if you already paid.")
            if order.quote.channels == ["jinshuju"] else self.tr("The final status will reflect any payment already received."),
            destructive=True, cancel_button=True,
        ):
            if self.order is order:
                self._request(api.close_order(id=order.id), self._order_received)
        elif self.order is order:
            self._refresh_order()

    def _render_order(self, layout: QVBoxLayout, order: models.OrderResponse, complete: bool) -> None:
        if order.status != "pending_payment":
            self.heading.setText(self.tr("Order details"))
            render_receipt(layout, order, self.wallet, complete, partial(self._open, WALLET))
            return
        quote = order.quote
        self.heading.setText(self.tr("Checkout"))
        layout.setSpacing(9)
        layout.addWidget(_center(_price(quote), "title"))
        layout.addWidget(_center(detailed(quote.name, credits_label(quote)), "caption"))
        expiry_ms = render_payment_code(layout, order)
        if expiry_ms is not None:
            self._expiry.start(expiry_ms)
        layout.addStretch()
        layout.addWidget(separator())
        _order_id(layout, order.id)
        actions = QHBoxLayout()
        actions.addWidget(identify(_button(self.tr("Cancel order"), self._close_order, "destructive"), "account.cancel-order"))
        actions.addStretch()
        later = _button(self.tr("View orders"), partial(self._open, ORDERS), "quiet")
        actions.addWidget(identify(later, "account.orders"))
        layout.addLayout(actions)

    def _verify(self, scope: ReauthScope, description: Callable[[], str]) -> None:
        self._cancel()
        self.account.hide()
        self.auth.start(scope=scope, identities=self.identities, description=description)
        self.auth.show()

    def _bind(self) -> None:
        self.account.hide()
        self.auth.start()
        self.auth.show()

    def _sign_out(self) -> None:
        if confirm_action(
            self, self.tr("Sign out?"), self.tr("Your local workspace and history will stay on this computer."),
            destructive=True, cancel_button=True,
        ):
            self.session.sign_out()


def require_chat(
    session: ConsumerSession, owner: QWidget, *, dialog_factory: Callable[[ConsumerSession, QWidget], QDialog] | None = None,
) -> bool:
    """Gate a chat message on a chat-enabled account. Signing in from the gate closes the dialog and lets the held message go out."""

    def can_chat() -> bool:
        active = session.active
        return active is not None and active.account.chat

    if can_chat():
        return True
    dialog = (dialog_factory or ConsumerAccountDialog)(session, owner)
    signing_in = session.active is None

    def admitted() -> None:
        if signing_in and can_chat():
            dialog.accept()

    session.changed.connect(admitted)
    try:
        dialog.exec()
    finally:
        session.changed.disconnect(admitted)
        dialog.deleteLater()
    return can_chat()
