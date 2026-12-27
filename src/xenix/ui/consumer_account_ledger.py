"""Present credit balances, usage, and the account ledger."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from math import fsum

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import (
    QHBoxLayout, QVBoxLayout,
)

from ..consumer_api import models
from .icons import icon
from .semantic_identity import identify

from .design import separator
from .consumer_account_widgets import (
    _credits, detailed,
    listing,
    CENTER, ORDERS, STORE, USAGE, _button, _center, _details, _label, _row, _time,
)


def render_wallet(
    layout: QVBoxLayout, me: models.MeResponse, wallet: models.WalletResponse, open_page: Callable[[int], None],
) -> None:
    layout.addStretch()
    layout.addWidget(_center(QCoreApplication.translate("ConsumerAccountDialog", "Available credits"), "caption"))
    amount = identify(_center(_credits(wallet.available), "title"), "account.balance")
    font = amount.font()
    font.setPointSizeF(27)
    amount.setFont(font)
    layout.addWidget(amount)
    if wallet.nextExpiryAt:
        expiry = QCoreApplication.translate("ConsumerAccountDialog", "Next expiry {date}").format(date=_time(wallet.nextExpiryAt))
        layout.addWidget(_center(expiry, "caption"))
    if not me.chat:
        layout.addWidget(_center(QCoreApplication.translate("ConsumerAccountDialog", "Xenix AI is unavailable."), "caption"))
    layout.addSpacing(10)
    shop = _button(QCoreApplication.translate("ConsumerAccountDialog", "Buy credits"), partial(open_page, STORE), "primary")
    shop.setMinimumWidth(146)
    layout.addWidget(identify(shop, "account.store"), 0, CENTER)
    layout.addStretch()
    layout.addWidget(separator())
    links = QHBoxLayout()
    for page, label, glyph, role in (
        (USAGE, QCoreApplication.translate("ConsumerAccountDialog", "Usage"), "ph.chart-bar", "account.usage"),
        (ORDERS, QCoreApplication.translate("ConsumerAccountDialog", "Orders"), "ph.receipt", "account.orders"),
    ):
        link = _button(label, partial(open_page, page), "quiet")
        link.setIcon(icon(glyph))
        links.addWidget(identify(link, role), 1)
    layout.addLayout(links)

def render_entries(
    layout: QVBoxLayout, me: models.MeResponse, wallet: models.WalletResponse | None,
    entries: list[models.WalletEntry],
) -> None:
    if wallet:
        buckets = wallet.buckets
        breakdown = [
            QCoreApplication.translate("ConsumerAccountDialog", "Free {n}").format(n=f"{buckets.free:,}") if buckets.free else "",
            QCoreApplication.translate("ConsumerAccountDialog", "Purchased {n}").format(n=f"{buckets.purchase:,}") if buckets.purchase else "",
            QCoreApplication.translate("ConsumerAccountDialog", "Plan {n}").format(n=f"{buckets.subscription:,}") if buckets.subscription else "",
            QCoreApplication.translate("ConsumerAccountDialog", "Opening balance {n}").format(n=f"{buckets.opening:,}") if buckets.opening else "",
        ]
        if any(breakdown):
            layout.addWidget(_label(listing(*breakdown), "caption"))
    for period in me.planPeriods or []:
        layout.addWidget(_label(f"{period.name}    {_time(period.startsAt)} – {_time(period.endsAt)}", "caption"))
    actions = {
        "grant": QCoreApplication.translate("ConsumerAccountDialog", "Granted"), "reserve": QCoreApplication.translate("ConsumerAccountDialog", "Reserved"), "settle": QCoreApplication.translate("ConsumerAccountDialog", "Charged"),
        "release": QCoreApplication.translate("ConsumerAccountDialog", "Released"), "expire": QCoreApplication.translate("ConsumerAccountDialog", "Expired"), "opening": QCoreApplication.translate("ConsumerAccountDialog", "Opening balance"),
        "legacy": QCoreApplication.translate("ConsumerAccountDialog", "Previous record"), "refund_freeze": QCoreApplication.translate("ConsumerAccountDialog", "Held for refund"),
        "refund_release": QCoreApplication.translate("ConsumerAccountDialog", "Refund hold released"), "refund_revoke": QCoreApplication.translate("ConsumerAccountDialog", "Refunded"),
        "merge_revoke": QCoreApplication.translate("ConsumerAccountDialog", "Removed on merge"),
    }
    if not entries:
        layout.addWidget(_label(QCoreApplication.translate("ConsumerAccountDialog", "No credit history yet."), "caption"))
        return
    holds = []
    for entry in entries:
        order_id = entry.source.reference if entry.source and entry.source.type == "order" else None
        reference = entry.requestId or order_id or entry.reference
        if entry.action in {"reserve", "release", "refund_freeze", "refund_release"}:
            holds.append(f"{_time(entry.createdAt)}    {actions[entry.action]}    {_credits(abs(entry.amount))}\n{reference}")
            continue
        row = _row(actions[entry.action], _credits(entry.amount, signed=True), None, _time(entry.createdAt))
        _details(layout, identify(row, "account.entry"), QCoreApplication.translate("ConsumerAccountDialog", "Reference") + "  " + reference)
    if holds:
        button = identify(_button(QCoreApplication.translate("ConsumerAccountDialog", "Temporary holds"), None, "quiet"), "account.holds")
        explanation = QCoreApplication.translate("ConsumerAccountDialog", "Holds and releases only affect available credits. See Usage for actual AI charges.")
        _details(layout, button, explanation + "\n\n" + "\n\n".join(holds))

def render_usage(layout: QVBoxLayout, usages: list[models.AiRequestResponse], next_cursor: str | None) -> None:
    groups: dict[tuple[str, str], list[models.AiRequestResponse]] = {}
    for usage in usages:
        if usage.state == "settled" and usage.charged:
            key = (_time(usage.acceptedAt)[:10], usage.operation)
            groups.setdefault(key, []).append(usage)
    if not groups:
        layout.addWidget(_label(QCoreApplication.translate("ConsumerAccountDialog", "No charges on this page."), "caption"))
    day = ""
    for (date, operation), items in groups.items():
        if date != day:
            day = date
            partial_day = next_cursor and date == _time(usages[-1].acceptedAt)[:10]
            layout.addWidget(_label(detailed(day, QCoreApplication.translate("ConsumerAccountDialog", "Partial day")) if partial_day else day, "caption"))
        title = QCoreApplication.translate("ConsumerAccountDialog", "Chat") if operation == "chat" else QCoreApplication.translate("ConsumerAccountDialog", "Embedding")
        charge = fsum(item.charged for item in items)
        row = _row(QCoreApplication.translate("ConsumerAccountDialog", "{name} × {n}").format(name=title, n=len(items)), f"−{_credits(charge)}", None)
        rows = []
        for item in items:
            tokens = " / ".join(str(n) if n is not None else "–" for n in (item.inputTokens, item.outputTokens))
            status = QCoreApplication.translate("ConsumerAccountDialog", "Interrupted") + "    " if item.outcome == "interrupted" else ""
            rows.append(
                f"{_time(item.acceptedAt)[11:]}    −{_credits(item.charged)}    " + status + QCoreApplication.translate("ConsumerAccountDialog", "Tokens in / out") + "  " + tokens
                + "\n" + QCoreApplication.translate("ConsumerAccountDialog", "Request ID   {id}").format(id=item.requestId)
            )
        _details(layout, identify(row, "account.usage-group"), "\n\n".join(rows))
