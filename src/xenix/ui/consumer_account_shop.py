"""Render purchase offers, order history, and checkout links."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from io import BytesIO
from typing import Literal

import segno
from PySide6.QtCore import QCoreApplication, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout,
)

from ..build_info import ENVIRONMENT_PURCHASES
from .consumer_notices import notice_label
from .design import COLORS, separator, style_button, style_panel
from .icons import icon, wechat_icon
from ..consumer_api import models
from .consumer_account_widgets import (
    CENTER, _AccountRow, _button, _center, _credits, detailed,
    listing,
    _label, _price, _row, _time,
)
from .consumer_auth import account_error
from .semantic_identity import identify, identify_repeated_item


def quote_terms(quote: models.QuoteResponse) -> str:
    if quote.kind == "plan":
        return QCoreApplication.translate("ConsumerAccountDialog", "{days}-day plan, renew manually").format(days=quote.validDays)
    if quote.validDays:
        return QCoreApplication.translate("ConsumerAccountDialog", "Credit pack, valid for {days} days").format(days=quote.validDays)
    return QCoreApplication.translate("ConsumerAccountDialog", "Credit pack, no expiry")

def credits_label(quote: models.QuoteResponse) -> str:
    return QCoreApplication.translate("ConsumerAccountDialog", "{credits} credits").format(credits=_credits(quote.credits))


type Channel = Literal["wechat", "mbd", "jinshuju"]


def payment_label(channel: Channel) -> str:
    if channel == "mbd":
        return QCoreApplication.translate("ConsumerAccountDialog", "WeChat Pay or Alipay via Mianbaoduo")
    return QCoreApplication.translate("ConsumerAccountDialog", "WeChat Pay")


def _amount(text: str) -> QLabel:
    label = _center(text, "title")
    font = label.font()
    font.setPointSizeF(25)
    label.setFont(font)
    return label


def _field(layout: QVBoxLayout, name: str, value: str) -> None:
    line = QHBoxLayout()
    line.setSpacing(16)
    key = _label(name, "caption")
    key.setWordWrap(False)
    line.addWidget(key)
    content = _label(value)
    content.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    line.addWidget(content, 1)
    layout.addLayout(line)


def _order_id(layout: QVBoxLayout, number: str) -> None:
    row = QHBoxLayout()
    row.setSpacing(8)
    caption = _label(QCoreApplication.translate("ConsumerAccountDialog", "Order ID"), "caption")
    caption.setWordWrap(False)
    row.addWidget(caption)
    value = identify(_label(number), "account.order-id")
    value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard)
    row.addWidget(value, 1)
    copy = identify(_button("", None, "quiet"), "account.copy-order-id")
    copy.setFixedWidth(32)
    copy.setIcon(icon("ph.copy"))
    description = QCoreApplication.translate("ConsumerAccountDialog", "Copy order ID")
    copy.setToolTip(description)
    copy.setAccessibleName(description)
    timer = QTimer(copy)
    timer.setSingleShot(True)
    timer.timeout.connect(lambda: copy.setIcon(icon("ph.copy")))

    def copy_id() -> None:
        QApplication.clipboard().setText(number)
        copy.setIcon(icon("ph.check", color=COLORS.success))
        timer.start(1500)

    copy.clicked.connect(copy_id)
    row.addWidget(copy)
    layout.addLayout(row)


def render_store(
    layout: QVBoxLayout, quotes: list[models.QuoteResponse], wallet: models.WalletResponse | None,
    choose: Callable[[models.QuoteResponse], None],
) -> None:
    if not quotes:
        layout.addWidget(_label(QCoreApplication.translate("ConsumerAccountDialog", "No offers are available.")))
        return
    layout.setSpacing(14)
    if wallet:
        layout.addWidget(_label(QCoreApplication.translate("ConsumerAccountDialog", "{n} credits available").format(
            n=_credits(wallet.available)), "caption"))
    for quote in quotes:
        card = QFrame()
        style_panel(card)
        row = QHBoxLayout(card)
        row.setContentsMargins(18, 15, 16, 15)
        row.setSpacing(16)
        details = QVBoxLayout()
        details.setSpacing(5)
        details.addWidget(_label(credits_label(quote), "title"))
        details.addWidget(_label(quote.name, "caption"))
        if quote.kind == "plan":
            details.addWidget(_label(quote_terms(quote), "caption"))
        row.addLayout(details, 1)
        price = _label(_price(quote), "heading")
        price.setWordWrap(False)
        row.addWidget(price)
        buy = _button(QCoreApplication.translate("ConsumerAccountDialog", "Buy"), partial(choose, quote), "secondary")
        buy.setMinimumWidth(74)
        buy.setAccessibleName(listing(buy.text(), quote.name, credits_label(quote), _price(quote)))
        row.addWidget(identify_repeated_item(buy, role="account.buy", item_reference=quote.quoteId))
        layout.addWidget(card)
    if all(q.kind == "pack" and not q.validDays for q in quotes):
        layout.addWidget(_label(QCoreApplication.translate("ConsumerAccountDialog", "Purchased credits never expire."), "caption"))
    if any(q.kind == "plan" for q in quotes):
        layout.addWidget(_label(QCoreApplication.translate("ConsumerAccountDialog",
            "Renewals start after the current period. Credits become available when the new period starts."
        ), "caption"))


def render_checkout(
    layout: QVBoxLayout, quote: models.QuoteResponse, selected: Channel, select: Callable[[Channel], None],
    confirm: Callable[[], None], retry: bool,
) -> None:
    layout.setSpacing(15)
    layout.addSpacing(8)
    layout.addWidget(_center(QCoreApplication.translate("ConsumerAccountDialog", "Amount due"), "caption"))
    layout.addWidget(_amount(_price(quote)))
    layout.addWidget(_center(detailed(quote.name, credits_label(quote))))
    layout.addWidget(_center(quote_terms(quote), "caption"))
    layout.addSpacing(8)
    layout.addWidget(separator())
    layout.addWidget(_label(QCoreApplication.translate("ConsumerAccountDialog", "Payment method"), "heading"))
    for channel in dict.fromkeys(quote.channels):
        option = _AccountRow()
        option.setAutoDefault(False)
        option.setCheckable(True)
        option.setChecked(channel == selected)
        option.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        option.setAutoExclusive(True)
        style_button(option, "row")
        option.setAccessibleName(payment_label(channel))
        line = QHBoxLayout(option)
        line.setContentsMargins(16, 14, 16, 14)
        line.setSpacing(12)
        mark = QLabel()
        glyph = wechat_icon(payment=True) if channel in ("wechat", "jinshuju") else icon("ph.wallet")
        mark.setPixmap(glyph.pixmap(QSize(26, 26), option.devicePixelRatioF()))
        line.addWidget(mark)
        text = QVBoxLayout()
        text.setSpacing(4)
        text.addWidget(_label(payment_label(channel)))
        if channel == "jinshuju":
            text.addWidget(_label(QCoreApplication.translate("ConsumerAccountDialog", "Payment page provided by Jinshuju"), "caption"))
        line.addLayout(text, 1)
        sign = QLabel()
        sign.setPixmap(icon("ph.check-circle-fill" if channel == selected else "ph.circle",
                            color=COLORS.ink if channel == selected else COLORS.control_border).pixmap(21))
        line.addWidget(sign)
        for label in option.findChildren(QLabel):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        option.clicked.connect(lambda _checked=False, method=channel: select(method))
        layout.addWidget(identify_repeated_item(option, role="account.payment-method", item_reference=channel))
    layout.addStretch(1)
    if ENVIRONMENT_PURCHASES:
        layout.addWidget(_center(QCoreApplication.translate(
            "Account", "Real payment. Credits stay here and do not transfer automatically to your public account.",
        ), "caption"))
    layout.addWidget(notice_label(purchase=True))
    pay = _button(QCoreApplication.translate("ConsumerAccountDialog", "Retry order") if retry
                  else QCoreApplication.translate("ConsumerAccountDialog", "Continue to payment"), confirm, "primary")
    pay.setMinimumHeight(42)
    layout.addWidget(identify(pay, "account.confirm-purchase"))


def render_receipt(
    layout: QVBoxLayout, order: models.OrderResponse, wallet: models.WalletResponse | None, complete: bool,
    finish: Callable[[], None],
) -> None:
    quote = order.quote
    layout.setSpacing(13)
    layout.addSpacing(10)
    if order.status == "fulfilled":
        mark = QLabel()
        mark.setPixmap(icon("ph.check-circle-fill", color=COLORS.success).pixmap(QSize(40, 40), mark.devicePixelRatioF()))
        layout.addWidget(mark, 0, CENTER)
    status = identify(_center(order_status(order), "heading"), "account.order-status")
    layout.addWidget(status)
    if complete and quote.kind == "pack":
        layout.addWidget(_amount("+" + credits_label(quote)))
        if wallet:
            layout.addWidget(_center(QCoreApplication.translate("ConsumerAccountDialog", "{n} credits available").format(
                n=_credits(wallet.available)), "caption"))
    else:
        layout.addWidget(_amount(_price(quote)))
    layout.addSpacing(8)
    layout.addWidget(separator())
    layout.addSpacing(2)
    _field(layout, QCoreApplication.translate("ConsumerAccountDialog", "Product"),
           quote.name if complete and quote.kind == "pack" else detailed(quote.name, credits_label(quote)))
    if complete:
        _field(layout, QCoreApplication.translate("ConsumerAccountDialog", "Paid amount"), _price(quote))
    if quote.kind == "pack" and order.status in ("paid", "fulfilled", "refund_pending", "refunded"):
        _field(layout, QCoreApplication.translate("ConsumerAccountDialog", "Credit validity"), quote_terms(quote))
    method = payment_label(quote.channels[0])
    if quote.channels == ["jinshuju"]:
        method = detailed(method, QCoreApplication.translate("ConsumerAccountDialog", "Jinshuju"))
    _field(layout, QCoreApplication.translate("ConsumerAccountDialog", "Payment method"), method)
    if not complete:
        _field(layout, QCoreApplication.translate("ConsumerAccountDialog", "Order placed"), _time(order.createdAt))
    _order_id(layout, order.id)
    layout.addStretch()
    if complete:
        done = _button(QCoreApplication.translate("ConsumerAccountDialog", "Done"), finish, "primary")
        done.setMinimumHeight(42)
        layout.addWidget(identify(done, "account.done"))


def order_status(order: models.OrderResponse) -> str:
    if order.quote.channels == ["jinshuju"] and order.status == "pending_payment":
        return QCoreApplication.translate("ConsumerAccountDialog", "Awaiting payment confirmation")
    return {
        "pending_payment": QCoreApplication.translate("ConsumerAccountDialog", "Awaiting payment"), "closing": QCoreApplication.translate("ConsumerAccountDialog", "Closing"),
        "closed": QCoreApplication.translate("ConsumerAccountDialog", "Closed"), "paid": QCoreApplication.translate("ConsumerAccountDialog", "Paid, applying credits"),
        "fulfilled": QCoreApplication.translate("ConsumerAccountDialog", "Credits added") if order.quote.kind == "pack" else QCoreApplication.translate("ConsumerAccountDialog", "Plan purchased"), "refund_pending": QCoreApplication.translate("ConsumerAccountDialog", "Refund in progress"),
        "refunded": QCoreApplication.translate("ConsumerAccountDialog", "Refunded"),
    }[order.status]

def render_orders(
    layout: QVBoxLayout, orders: list[models.OrderResponse], open_order: Callable[[str], None],
) -> None:
    if not orders:
        layout.addWidget(_label(QCoreApplication.translate("ConsumerAccountDialog", "No orders yet.")))
        return
    for order in orders:
        summary = listing(_time(order.createdAt), order_status(order))
        row = _row(order.quote.name, _price(order.quote), partial(open_order, order.id), summary)
        layout.addWidget(identify_repeated_item(row, role="account.view-order", item_reference=order.id))


def render_payment_code(layout: QVBoxLayout, order: models.OrderResponse) -> int | None:
    expires = datetime.fromisoformat(order.expiresAt)
    remaining = (expires - datetime.now(UTC)).total_seconds()
    if remaining <= 0:
        layout.addWidget(_label(QCoreApplication.translate("ConsumerAccountDialog", "Payment code expired. Checking the order status…")))
        return None
    jinshuju = order.quote.channels == ["jinshuju"]
    if order.payment is None:
        text = (
            QCoreApplication.translate("ConsumerAccountDialog", "Checkout is closed. If you paid, check your order status.")
            if jinshuju else QCoreApplication.translate("ConsumerAccountDialog", "Preparing payment code…")
        )
        layout.addWidget(_label(text))
        return None
    storefront = order.quote.channels != ["wechat"]
    url = order.payment.codeUrl
    prefix = (
        r"https://jinshuju[.]net/f/[A-Za-z0-9_-]{1,128}[?]x_field_1=" if jinshuju else
        r"https://mbd[.]pub/o/bread/[a-zA-Z0-9_-]+(?:%3D){0,2}[?]out_order_id="
    )
    if storefront and not re.fullmatch(prefix + order.id.replace("-", ""), url):
        layout.addWidget(_label(account_error("invalid_response")))
        return None
    try:
        qr = segno.make_qr(url)
    except segno.DataOverflowError:
        layout.addWidget(_label(account_error("invalid_response")))
        return None
    image = BytesIO()
    qr.save(image, kind="png", scale=max(1, 200 // qr.symbol_size()[0]))
    pixmap = QPixmap()
    pixmap.loadFromData(image.getvalue())
    code = identify(QLabel(), "account.payment-qr")
    code.setPixmap(pixmap)
    code.setAccessibleName(
        QCoreApplication.translate("ConsumerAccountDialog", "Jinshuju checkout code") if jinshuju
        else QCoreApplication.translate("ConsumerAccountDialog", "Mianbaoduo checkout code") if storefront
        else QCoreApplication.translate("ConsumerAccountDialog", "WeChat payment code")
    )
    layout.addWidget(code, 0, Qt.AlignmentFlag.AlignHCenter)
    local_expiry = expires.astimezone()
    deadline = local_expiry.strftime("%H:%M" if local_expiry.date() == datetime.now().date() else "%Y-%m-%d %H:%M")
    if storefront:
        text = (
            QCoreApplication.translate("ConsumerAccountDialog", "Open Jinshuju checkout") if jinshuju else
            QCoreApplication.translate("ConsumerAccountDialog", "Open Mianbaoduo for WeChat Pay or Alipay")
        )
        def open_checkout() -> None:
            QDesktopServices.openUrl(QUrl(url))

        button = _button(text, open_checkout, "primary")
        button.setMinimumWidth(196)
        button.setMinimumHeight(38)
        layout.addWidget(identify(button, "account.open-checkout"), 0, Qt.AlignmentFlag.AlignHCenter)
    instruction = (
        QCoreApplication.translate(
            "ConsumerAccountDialog", "Scan in WeChat by {time}. Credits are added automatically."
        ) if jinshuju else QCoreApplication.translate("ConsumerAccountDialog", "Scan with WeChat before {time}")
    )
    hint = _label(instruction.format(time=deadline), "caption")
    hint.setWordWrap(True)
    hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
    layout.addWidget(hint)
    return min(2_147_483_647, int(remaining * 1000) + 1)
