"""Consumer wallet, order projections and sign-in methods, over the generated API."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from io import BytesIO
from uuid import uuid4

import segno
from PySide6.QtCore import QEvent, QSize, Qt, QTimer
from PySide6.QtGui import QKeySequence, QPixmap, QShortcut
from PySide6.QtNetwork import QNetworkReply
from PySide6.QtWidgets import (
    QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from ..consumer import AccountSession, ConsumerSession
from ..consumer_api import models
from ..consumer_api import operations as api
from .consumer_auth import ConsumerAuth, ReauthScope, account_error, identity_icon, identity_label
from .design import COLORS, ButtonRole, TextRole, apply_theme, style_button, style_scrollbar, style_text
from .dialogs import confirm_action
from .icons import icon, wechat_icon
from .motion import reveal
from .semantic_identity import identify, identify_repeated_item

WALLET, STORE, ORDERS, USAGE, SECURITY, METHODS, DEVICES, ENTRIES = range(8)
CENTER = Qt.AlignmentFlag.AlignHCenter


def _time(value: str) -> str:
    return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M")


def _price(quote: models.QuoteResponse) -> str:
    return f"¥{quote.amount // 100:,}.{quote.amount % 100:02d}"


def _label(text: str, role: TextRole = "body") -> QLabel:
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    style_text(label, role)
    label.setText(text)
    return label


def _center(text: str, role: TextRole = "body") -> QLabel:
    label = _label(text, role)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return label


def _button(text: str, action: Callable[[], None] | None, role: ButtonRole = "secondary") -> QPushButton:
    button = QPushButton(text)
    button.setAutoDefault(False)
    style_button(button, role)
    if action is not None:
        button.clicked.connect(lambda: action())
    return button


def _row(title: str, value: str, action: Callable[[], None] | None, caption: str = "") -> QPushButton:
    button = _button("", action, "quiet")
    button.setAccessibleName(" · ".join(filter(None, (title, caption, value))))
    button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    line = QHBoxLayout(button)
    line.setContentsMargins(8, 9, 8, 9)
    copy = QVBoxLayout()
    copy.setSpacing(3)
    copy.addWidget(_label(title))
    if caption:
        copy.addWidget(_label(caption, "caption"))
    line.addLayout(copy, 1)
    if value:
        amount = _label(value, "heading")
        amount.setWordWrap(False)
        line.addWidget(amount)
    arrow = QLabel()
    arrow.setPixmap(icon("ph.caret-right").pixmap(14))
    if action is None:
        button.toggled.connect(lambda opened: arrow.setPixmap(icon("ph.caret-down" if opened else "ph.caret-right").pixmap(14)))
    line.addWidget(arrow)
    for label in button.findChildren(QLabel):
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
    button.setMinimumHeight(max(48, line.sizeHint().height()))
    return button


def _separator() -> QFrame:
    line = QFrame()
    line.setFixedHeight(1)
    line.setStyleSheet(f"background: {COLORS.line}")
    return line


def _details(layout: QVBoxLayout, button: QPushButton, text: str) -> None:
    detail = _label(text, "caption")
    detail.hide()
    button.setCheckable(True)
    button.toggled.connect(detail.setVisible)
    button.toggled.connect(lambda expanded: reveal(detail) if expanded else None)
    layout.addWidget(button)
    layout.addWidget(detail)


class ConsumerAccountButton(QPushButton):
    """Keep account identity out of the shared workbench title bar."""

    def __init__(self, session: ConsumerSession, open_account: Callable[[QWidget], None]) -> None:
        super().__init__()
        identify(self, "workbench.account")
        self._session = session
        self.clicked.connect(lambda: open_account(self.window()))
        session.changed.connect(self._refresh)
        self._refresh()

    def _refresh(self) -> None:
        self.setIcon(icon("ph.user-circle-fill" if self._session.active else "ph.user-circle"))
        if self._session.restoring:
            self.setText(self.tr("Signing in…"))
        elif self._session.active:
            self.setText(self.tr("My account"))
        else:
            self.setText(self.tr("Sign in"))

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
        body.addLayout(header)
        self.view = QScrollArea()
        self.view.setWidgetResizable(True)
        self.view.setFrameShape(QFrame.Shape.NoFrame)
        style_scrollbar(self.view.verticalScrollBar(), transient=True)
        body.addWidget(self.view, 1)
        self.message = identify(_label("", "caption"), "account.status")
        self.refresh = identify(_button("", self._reload, "quiet"), "account.refresh")
        status = QHBoxLayout()
        status.addWidget(self.message, 1)
        status.addWidget(self.refresh)
        body.addLayout(status)
        QShortcut(QKeySequence.StandardKey.Refresh, self.account, self._reload)
        self.resize(448, 392)
        self.session.changed.connect(self._account_changed)
        self.retranslate_ui()
        self._account_changed()

    def _reset_data(self) -> None:
        self.wallet: models.WalletResponse | None = None
        self.quotes: list[models.QuoteResponse] = []
        self.entries: list[models.WalletEntry] = []
        self.orders: list[models.OrderResponse] = []
        self.order: models.OrderResponse | None = None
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
        self._clear_view()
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
        self.page = page
        self.loaded = None
        self.next_cursor = None
        self._message("")
        self._reload()
        self.account.setFocus()

    def _back(self) -> None:
        if self.order:
            self._open(ORDERS if self.page == ORDERS else STORE)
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
        elif self.page == WALLET:
            self._refresh_balance()
        elif self.page == STORE:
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
            self.session.active = AccountSession(me, active.token)
            self._request(api.get_wallet(), wallet)

        def wallet(result: models.WalletResponse) -> None:
            self.wallet = result
            if self.page == WALLET:
                self.loaded = WALLET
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
        active = self.session.active
        if not active:
            return
        me = active.account
        home = self.page == WALLET
        self.profile.setVisible(home)
        purchase_complete = self.page == STORE and self.order is not None and self.order.status == "fulfilled"
        self.back.setVisible(not home and not purchase_complete)
        self.heading.setVisible(not home and not purchase_complete)
        self.payment_mark.setVisible(self.order is not None and self.order.status == "pending_payment")
        name = me.email or self.tr("Xenix account") + " · " + me.id[:8]
        self.profile.setText(self.profile.fontMetrics().elidedText(name, Qt.TextElideMode.ElideMiddle, 280) + "  ›")
        self.profile.setToolTip(name + " · " + self.tr("Account and security"))
        titles = {
            WALLET: "", STORE: self.tr("Buy credits"), ORDERS: self.tr("Orders"), USAGE: self.tr("Usage"),
            SECURITY: self.tr("Account and security"), METHODS: self.tr("Sign-in methods"),
            DEVICES: self.tr("Signed-in sessions"), ENTRIES: self.tr("Credit history"),
        }
        self.heading.setText(titles[self.page])
        view = QWidget()
        layout = QVBoxLayout(view)
        layout.setSpacing(8)
        layout.setContentsMargins(4, 4, 4, 2)
        if self.order:
            self._render_order(layout, self.order, purchase_complete)
        elif self.loaded == self.page:
            if home and self.wallet:
                self._render_wallet(layout, me, self.wallet)
            elif self.page == STORE:
                self._render_store(layout)
            elif self.page == ORDERS:
                self._render_orders(layout)
            elif self.page == USAGE:
                self._render_usage(layout)
            elif self.page == ENTRIES:
                self._render_entries(layout, me)
            else:
                self._render_security(layout)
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
            displayed = (self.page, self.order.status if self.order else None)
            if displayed != self._displayed:
                self._displayed = displayed
                reveal(self.view.viewport())

    def _render_wallet(self, layout: QVBoxLayout, me: models.MeResponse, wallet: models.WalletResponse) -> None:
        layout.addStretch()
        layout.addWidget(_center(self.tr("Available credits"), "caption"))
        amount = identify(_center(f"{wallet.available:,}", "title"), "account.balance")
        font = amount.font()
        font.setPointSizeF(27)
        amount.setFont(font)
        layout.addWidget(amount)
        if wallet.nextExpiryAt:
            expiry = self.tr("Next expiry {date}").format(date=_time(wallet.nextExpiryAt))
            layout.addWidget(_center(expiry, "caption"))
        if not me.chat:
            layout.addWidget(_center(self.tr("Xenix AI is unavailable."), "caption"))
        layout.addSpacing(10)
        shop = _button(self.tr("Buy credits"), partial(self._open, STORE), "primary")
        shop.setMinimumWidth(146)
        layout.addWidget(identify(shop, "account.store"), 0, CENTER)
        layout.addStretch()
        layout.addWidget(_separator())
        links = QHBoxLayout()
        for page, label, glyph, role in (
            (USAGE, self.tr("Usage"), "ph.chart-bar", "account.usage"),
            (ORDERS, self.tr("Orders"), "ph.receipt", "account.orders"),
        ):
            link = _button(label, partial(self._open, page), "quiet")
            link.setIcon(icon(glyph))
            links.addWidget(identify(link, role), 1)
        layout.addLayout(links)

    def _render_entries(self, layout: QVBoxLayout, me: models.MeResponse) -> None:
        if self.wallet:
            buckets = self.wallet.buckets
            breakdown = [
                self.tr("Free {n}").format(n=f"{buckets.free:,}") if buckets.free else "",
                self.tr("Purchased {n}").format(n=f"{buckets.purchase:,}") if buckets.purchase else "",
                self.tr("Plan {n}").format(n=f"{buckets.subscription:,}") if buckets.subscription else "",
                self.tr("Opening balance {n}").format(n=f"{buckets.opening:,}") if buckets.opening else "",
            ]
            if any(breakdown):
                layout.addWidget(_label("   ·   ".join(filter(None, breakdown)), "caption"))
        for period in me.planPeriods or []:
            layout.addWidget(_label(f"{period.name}    {_time(period.startsAt)} – {_time(period.endsAt)}", "caption"))
        actions = {
            "grant": self.tr("Granted"), "reserve": self.tr("Reserved"), "settle": self.tr("Charged"),
            "release": self.tr("Released"), "expire": self.tr("Expired"), "opening": self.tr("Opening balance"),
            "legacy": self.tr("Previous record"), "refund_freeze": self.tr("Held for refund"),
            "refund_release": self.tr("Refund hold released"), "refund_revoke": self.tr("Refunded"),
            "merge_revoke": self.tr("Removed on merge"),
        }
        if not self.entries:
            layout.addWidget(_label(self.tr("No credit history yet."), "caption"))
            return
        holds = []
        for entry in self.entries:
            order_id = entry.source.reference if entry.source and entry.source.type == "order" else None
            reference = entry.requestId or order_id or entry.reference
            if entry.action in {"reserve", "release", "refund_freeze", "refund_release"}:
                holds.append(f"{_time(entry.createdAt)}    {actions[entry.action]}    {abs(entry.amount):,}\n{reference}")
                continue
            row = _row(actions[entry.action], f"{entry.amount:+,}", None, _time(entry.createdAt))
            _details(layout, identify(row, "account.entry"), self.tr("Reference") + "  " + reference)
        if holds:
            button = identify(_button(self.tr("Temporary holds"), None, "quiet"), "account.holds")
            explanation = self.tr("Holds and releases only affect available credits. See Usage for actual AI charges.")
            _details(layout, button, explanation + "\n\n" + "\n\n".join(holds))

    def _render_usage(self, layout: QVBoxLayout) -> None:
        groups: dict[tuple[str, str], list[models.AiRequestResponse]] = {}
        for usage in self.usage:
            if usage.state == "settled" and usage.charged:
                key = (_time(usage.acceptedAt)[:10], usage.operation)
                groups.setdefault(key, []).append(usage)
        if not groups:
            layout.addWidget(_label(self.tr("No charges on this page."), "caption"))
        day = ""
        for (date, operation), items in groups.items():
            if date != day:
                day = date
                partial_day = self.next_cursor and date == _time(self.usage[-1].acceptedAt)[:10]
                layout.addWidget(_label(day + (" · " + self.tr("Partial day") if partial_day else ""), "caption"))
            title = self.tr("Chat") if operation == "chat" else self.tr("Embedding")
            charge = sum(item.charged for item in items)
            row = _row(self.tr("{name} × {n}").format(name=title, n=len(items)), f"−{charge:,}", None)
            rows = []
            for item in items:
                tokens = " / ".join(str(n) if n is not None else "–" for n in (item.inputTokens, item.outputTokens))
                status = self.tr("Interrupted") + "    " if item.outcome == "interrupted" else ""
                rows.append(
                    f"{_time(item.acceptedAt)[11:]}    −{item.charged:,}    " + status + self.tr("Tokens in / out") + "  " + tokens
                    + "\n" + self.tr("Request ID   {id}").format(id=item.requestId)
                )
            _details(layout, identify(row, "account.usage-group"), "\n\n".join(rows))

    def _terms(self, quote: models.QuoteResponse) -> str:
        if quote.kind == "plan":
            return self.tr("{days}-day plan, renew manually").format(days=quote.validDays)
        if quote.validDays:
            return self.tr("Credit pack, valid for {days} days").format(days=quote.validDays)
        return self.tr("Credit pack, no expiry")

    def _render_store(self, layout: QVBoxLayout) -> None:
        if not self.quotes:
            layout.addWidget(_label(self.tr("No offers are available.")))
            return
        payment = QHBoxLayout()
        mark = QLabel()
        mark.setPixmap(self.payment_mark.pixmap())
        payment.addWidget(mark)
        payment.addWidget(_label(self.tr("Pay with WeChat"), "caption"), 1)
        layout.addLayout(payment)
        for quote in self.quotes:
            quantity = self.tr("{credits} credits").format(credits=f"{quote.credits:,}")
            title = f"{quote.name} · {quantity}"
            if quote.quoteId in self.session.checkout_keys:
                title = self.tr("Retry order") + " · " + title
            buy = _row(title, _price(quote), partial(self._buy, quote), self._terms(quote))
            layout.addWidget(identify_repeated_item(buy, role="account.buy", item_reference=quote.quoteId))
        if self.session.active and self.session.active.account.planPeriods and any(q.kind == "plan" for q in self.quotes):
            layout.addWidget(_label(self.tr(
                "Renewals start after the current period. Credits become available when the new period starts."
            ), "caption"))

    def _buy(self, quote: models.QuoteResponse) -> None:
        key = self.session.checkout_keys.setdefault(quote.quoteId, str(uuid4()))

        def created(order: models.OrderResponse) -> None:
            if order.quote.quoteId != quote.quoteId:
                self._message(account_error("invalid_response"), retry=True)
                return
            self._order_received(order)

        self._request(api.create_order(
            body={"quoteId": quote.quoteId, "channel": "wechat"}, idempotency_key=key,
        ), created)

    def _status(self, order: models.OrderResponse) -> str:
        return {
            "pending_payment": self.tr("Awaiting payment"), "closing": self.tr("Closing"),
            "closed": self.tr("Closed"), "paid": self.tr("Paid, applying credits"),
            "fulfilled": self.tr("Credits added") if order.quote.kind == "pack" else self.tr("Plan purchased"), "refund_pending": self.tr("Refund in progress"),
            "refunded": self.tr("Refunded"),
        }[order.status]

    def _render_orders(self, layout: QVBoxLayout) -> None:
        if not self.orders:
            layout.addWidget(_label(self.tr("No orders yet.")))
            return
        for order in self.orders:
            summary = _time(order.createdAt) + " · " + self._status(order)
            open_order = partial(self._request, api.get_order(id=order.id), self._order_received)
            row = _row(order.quote.name, _price(order.quote), open_order, summary)
            layout.addWidget(identify_repeated_item(row, role="account.view-order", item_reference=order.id))

    def _order_received(self, order: models.OrderResponse) -> None:
        previous = self.order
        if previous and previous.id != order.id:
            self._message(account_error("invalid_response"), retry=True)
            return
        self._poll.stop()
        self.order = order
        if order.status in ("closed", "fulfilled", "refunded"):
            self.session.checkout_keys.pop(order.quote.quoteId, None)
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
            self.tr("The final status will reflect any payment already received."),
            destructive=True, cancel_button=True,
        ):
            if self.order is order:
                self._request(api.close_order(id=order.id), self._order_received)
        elif self.order is order:
            self._refresh_order()

    def _render_order(self, layout: QVBoxLayout, order: models.OrderResponse, complete: bool) -> None:
        quote = order.quote
        pending = order.status == "pending_payment"
        self.heading.setText(self.tr("WeChat Pay") if pending else self.tr("Order details"))
        quantity = self.tr("{credits} credits").format(credits=f"{quote.credits:,}")
        layout.addStretch()
        if complete:
            check = QLabel()
            check.setPixmap(icon("ph.check-circle-fill", color=COLORS.success).pixmap(QSize(36, 36), self.devicePixelRatioF()))
            layout.addWidget(check, 0, CENTER)
        summary = f"{quote.name} · {quantity}"
        if not pending and self.page == STORE:
            summary += " · " + _price(quote)
        if pending and (self.page == ORDERS or quote.validDays):
            summary += " · " + self._terms(quote)
        layout.addWidget(_center(summary))
        if pending:
            layout.addWidget(_center(_price(quote), "title"))
            remaining = (datetime.fromisoformat(order.expiresAt) - datetime.now(UTC)).total_seconds()
            if remaining <= 0:
                layout.addWidget(_label(self.tr("Payment code expired. Checking the order status…")))
            elif order.payment is None:
                layout.addWidget(_label(self.tr("Preparing payment code…")))
            else:
                try:
                    qr = segno.make_qr(order.payment.codeUrl)
                except segno.DataOverflowError:
                    layout.addWidget(_label(account_error("invalid_response")))
                else:
                    image = BytesIO()
                    qr.save(image, kind="png", scale=max(1, 166 // qr.symbol_size()[0]))
                    pixmap = QPixmap()
                    pixmap.loadFromData(image.getvalue())
                    code = identify(QLabel(), "account.payment-qr")
                    code.setPixmap(pixmap)
                    code.setAccessibleName(self.tr("WeChat payment code"))
                    layout.addWidget(code, 0, Qt.AlignmentFlag.AlignHCenter)
                    expires = datetime.fromisoformat(order.expiresAt).astimezone()
                    deadline = expires.strftime("%H:%M" if expires.date() == datetime.now().date() else "%Y-%m-%d %H:%M")
                    hint = _label(self.tr("Scan with WeChat before {time}").format(time=deadline), "caption")
                    hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    layout.addWidget(hint)
                    self._expiry.start(min(2_147_483_647, int(remaining * 1000) + 1))
            layout.addStretch()
            actions = QHBoxLayout()
            cancel = _button(self.tr("Cancel order"), self._close_order, "destructive")
            actions.addWidget(identify(cancel, "account.cancel-order"))
            actions.addStretch()
            later = _button(self.tr("Pay later"), partial(self._open, ORDERS), "quiet")
            actions.addWidget(identify(later, "account.orders"))
            layout.addLayout(actions)
            return
        status = identify(_center(self._status(order), "title"), "account.order-status")
        layout.addWidget(status)
        if self.wallet and order.status in ("fulfilled", "refunded", "refund_pending"):
            available = self.tr("{n} credits available").format(n=f"{self.wallet.available:,}")
            layout.addWidget(_center(available, "caption"))
        if self.page == ORDERS:
            layout.addWidget(_center(_price(quote) + "  ·  " + self._terms(quote)))
            reference = _button(self.tr("Order ID"), None, "quiet")
            _details(layout, reference, order.id)
        if complete:
            layout.addSpacing(12)
        else:
            layout.addStretch()
        done = _button(self.tr("Done"), partial(self._open, WALLET), "primary")
        done.setMinimumWidth(128)
        layout.addWidget(identify(done, "account.done"), 0, CENTER)
        if complete:
            layout.addStretch()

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

    def _render_security(self, layout: QVBoxLayout) -> None:
        if self.page == SECURITY:
            methods = _row(self.tr("Sign-in methods"), "", partial(self._open, METHODS))
            devices = _row(self.tr("Signed-in sessions"), "", partial(self._open, DEVICES))
            layout.addWidget(identify(methods, "account.methods"))
            layout.addWidget(identify(devices, "account.devices"))
            layout.addStretch(2)
            layout.addWidget(_separator())
            signout = _button(self.tr("Sign out"), self._sign_out, "destructive")
            layout.addWidget(identify(signout, "account.sign-out"))
        elif self.page == METHODS:
            self._render_methods(layout)
        else:
            self._render_devices(layout)

    def _render_methods(self, layout: QVBoxLayout) -> None:
        methods = QGridLayout()
        methods.setColumnStretch(2, 1)
        for row, identity in enumerate(self.identities):
            mark = QLabel()
            mark.setPixmap(identity_icon(identity.kind).pixmap(QSize(21, 21), self.devicePixelRatioF()))
            methods.addWidget(mark, row, 0)
            if identity.kind == "wechat":
                methods.addWidget(_label(identity_label(identity)), row, 1, 1, 2)
            else:
                kind = self.tr("Email") if identity.kind == "email" else self.tr("Phone")
                methods.addWidget(_label(kind), row, 1)
                methods.addWidget(_label(identity.label), row, 2)

            def describe_unlink(target: models.IdentityResponse = identity) -> str:
                return self.tr("Verify to unlink {identity}.").format(identity=identity_label(target))

            unlink = _button(self.tr("Unlink"), partial(self._verify,
                {"action": "unlink_identity", "targetId": identity.id}, describe_unlink,
            ), "destructive")
            unlink.setEnabled(len(self.identities) > 1)
            if not unlink.isEnabled():
                unlink.setToolTip(account_error("last_identity"))
            methods.addWidget(identify(unlink, "account.unlink"), row, 3)
        layout.addLayout(methods)
        layout.addWidget(identify(_button(self.tr("Link method"), self._bind), "account.bind"))
        if self.session.active:
            reference = _button(self.tr("Account ID"), None, "quiet")
            _details(layout, reference, self.session.active.account.id)

    def _render_devices(self, layout: QVBoxLayout) -> None:
        for session in self.sessions:
            row = QHBoxLayout()
            if session.current:
                row.addWidget(_label(self.tr("This computer")), 1)
                expiry = _label(self.tr("Expires {time}").format(time=_time(session.expiresAt)), "caption")
                expiry.setWordWrap(False)
                row.addWidget(expiry)
            else:
                row.addWidget(_label(self.tr("Signed in {time}").format(time=_time(session.createdAt))), 1)

                def describe_revoke(at: str = session.createdAt) -> str:
                    return self.tr("Verify to revoke the session started {time}.").format(time=_time(at))

                revoke = _button(self.tr("Revoke"), partial(self._verify,
                    {"action": "revoke_session", "targetId": session.id}, describe_revoke,
                ), "destructive")
                row.addWidget(identify(revoke, "account.revoke"))
            layout.addLayout(row)
        if not any(not device.current for device in self.sessions):
            return
        all_sessions = _button(self.tr("Sign out everywhere"), lambda: self._verify(
            {"action": "revoke_all_sessions"}, lambda: self.tr("Verify to end all sessions, including this one."),
        ), "destructive")
        layout.addWidget(identify(all_sessions, "account.revoke-all"), 0, Qt.AlignmentFlag.AlignRight)
