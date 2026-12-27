"""Render purchase offers, order history, and checkout links."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from io import BytesIO

import segno
from PySide6.QtCore import QCoreApplication, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QVBoxLayout,
)

from ..consumer import ConsumerSession
from ..consumer_api import models
from .consumer_account_widgets import (
    _button, _credits, detailed,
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

def render_store(
    layout: QVBoxLayout, quotes: list[models.QuoteResponse], session: ConsumerSession,
    payment_mark: QPixmap, buy_quote: Callable[[models.QuoteResponse], None],
) -> None:
    if not quotes:
        layout.addWidget(_label(QCoreApplication.translate("ConsumerAccountDialog", "No offers are available.")))
        return
    payment = QHBoxLayout()
    if quotes[0].channels == ("jinshuju",):
        title = QCoreApplication.translate("ConsumerAccountDialog", "Jinshuju checkout · Manual payment review")
    elif quotes[0].channels == ("mbd",):
        title = QCoreApplication.translate("ConsumerAccountDialog", "WeChat Pay or Alipay via Mianbaoduo")
    else:
        mark = QLabel()
        mark.setPixmap(payment_mark)
        payment.addWidget(mark)
        title = QCoreApplication.translate("ConsumerAccountDialog", "Pay with WeChat")
    payment.addWidget(_label(title, "caption"), 1)
    layout.addLayout(payment)
    for quote in quotes:
        quantity = QCoreApplication.translate("ConsumerAccountDialog", "{credits} credits").format(credits=_credits(quote.credits))
        title = detailed(quote.name, quantity)
        if quote.quoteId in session.checkout_keys:
            title = listing(QCoreApplication.translate("ConsumerAccountDialog", "Retry order"), title)
        buy = _row(title, _price(quote), partial(buy_quote, quote), quote_terms(quote))
        layout.addWidget(identify_repeated_item(buy, role="account.buy", item_reference=quote.quoteId))
    if session.active and session.active.account.planPeriods and any(q.kind == "plan" for q in quotes):
        layout.addWidget(_label(QCoreApplication.translate("ConsumerAccountDialog",
            "Renewals start after the current period. Credits become available when the new period starts."
        ), "caption"))

def order_status(order: models.OrderResponse) -> str:
    if order.quote.channels == ("jinshuju",) and order.status == "pending_payment":
        return QCoreApplication.translate("ConsumerAccountDialog", "Awaiting payment or review")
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
    jinshuju = order.quote.channels == ("jinshuju",)
    if order.payment is None:
        text = (
            QCoreApplication.translate("ConsumerAccountDialog", "Checkout is closed. If you paid, please wait for review.")
            if jinshuju else QCoreApplication.translate("ConsumerAccountDialog", "Preparing payment code…")
        )
        layout.addWidget(_label(text))
        return None
    storefront = order.quote.channels != ("wechat",)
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
    qr.save(image, kind="png", scale=max(1, 166 // qr.symbol_size()[0]))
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

        button = _button(text, open_checkout)
        layout.addWidget(identify(button, "account.open-checkout"), 0, Qt.AlignmentFlag.AlignHCenter)
    instruction = (
        QCoreApplication.translate(
            "ConsumerAccountDialog", "Pay before {time}. Credits are added after manual review. Please pay only once."
        ) if jinshuju else QCoreApplication.translate("ConsumerAccountDialog", "Scan with WeChat before {time}")
    )
    hint = _label(instruction.format(time=deadline), "caption")
    hint.setWordWrap(True)
    hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
    layout.addWidget(hint)
    return min(2_147_483_647, int(remaining * 1000) + 1)
