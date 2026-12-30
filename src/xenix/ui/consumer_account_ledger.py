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
    CENTER, ORDERS, STORE, USAGE, VALIDITY, _button, _center, _details, _label, _row, _time,
)


def render_wallet(
    layout: QVBoxLayout, me: models.MeResponse, wallet: models.WalletResponse, open_page: Callable[[int], None],
    *, full: bool,
) -> None:
    layout.addStretch()
    layout.addWidget(_center(QCoreApplication.translate("ConsumerAccountDialog", "Available credits"), "caption"))
    amount = identify(_center(_credits(wallet.available, full=full), "title"), "account.balance")
    font = amount.font()
    font.setPointSizeF(27)
    amount.setFont(font)
    layout.addWidget(amount)
    if wallet.validity:
        first = wallet.validity[0]
        if first.expiresAt:
            summary = QCoreApplication.translate("ConsumerAccountDialog", "{n} credits expire on {date}").format(
                n=_credits(first.available, full=full), date=_time(first.expiresAt),
            )
        else:
            summary = QCoreApplication.translate("ConsumerAccountDialog", "No expiry")
        link = _button(summary + "  ›", partial(open_page, VALIDITY), "quiet")
        layout.addWidget(identify(link, "account.validity"), 0, CENTER)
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


def _breakdown(buckets: models.Buckets, *, full: bool) -> str:
    return listing(
        QCoreApplication.translate("ConsumerAccountDialog", "Free {n}").format(n=_credits(buckets.free, full=full)) if buckets.free else "",
        QCoreApplication.translate("ConsumerAccountDialog", "Purchased {n}").format(n=_credits(buckets.purchase, full=full)) if buckets.purchase else "",
        QCoreApplication.translate("ConsumerAccountDialog", "Plan {n}").format(n=_credits(buckets.subscription, full=full)) if buckets.subscription else "",
        QCoreApplication.translate("ConsumerAccountDialog", "Opening balance {n}").format(n=_credits(buckets.opening, full=full)) if buckets.opening else "",
    )


def render_validity(layout: QVBoxLayout, wallet: models.WalletResponse, *, full: bool) -> None:
    if not wallet.validity:
        layout.addWidget(_label(QCoreApplication.translate("ConsumerAccountDialog", "No available credits."), "caption"))
        return
    for index, item in enumerate(wallet.validity):
        if index:
            layout.addWidget(separator())
        row = QHBoxLayout()
        when = (QCoreApplication.translate("ConsumerAccountDialog", "Expires on {date}").format(date=_time(item.expiresAt))
                if item.expiresAt else QCoreApplication.translate("ConsumerAccountDialog", "No expiry"))
        row.addWidget(_label(when), 1)
        amount = QCoreApplication.translate("ConsumerAccountDialog", "{credits} credits").format(credits=_credits(item.available, full=full))
        row.addWidget(identify(_label(amount, "heading"), "account.validity-amount"))
        layout.addLayout(row)
        layout.addWidget(identify(_label(_breakdown(item.buckets, full=full), "caption"), "account.validity-source"))
        layout.addSpacing(6)


def render_entries(
    layout: QVBoxLayout, me: models.MeResponse, wallet: models.WalletResponse | None,
    entries: list[models.WalletEntry], *, full: bool,
) -> None:
    if wallet and (breakdown := _breakdown(wallet.buckets, full=full)):
        layout.addWidget(_label(breakdown, "caption"))
    for period in me.planPeriods or []:
        layout.addWidget(_label(f"{period.name}    {_time(period.startsAt)} – {_time(period.endsAt)}", "caption"))
    actions = {
        "grant": QCoreApplication.translate("ConsumerAccountDialog", "Granted"), "reserve": QCoreApplication.translate("ConsumerAccountDialog", "Reserved"), "settle": QCoreApplication.translate("ConsumerAccountDialog", "Charged"),
        "release": QCoreApplication.translate("ConsumerAccountDialog", "Released"), "expire": QCoreApplication.translate("ConsumerAccountDialog", "Expired"), "opening": QCoreApplication.translate("ConsumerAccountDialog", "Opening balance"),
        "precharge": QCoreApplication.translate("ConsumerAccountDialog", "AI precharge"),
        "precharge_return": QCoreApplication.translate("ConsumerAccountDialog", "Precharge returned"),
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
            holds.append(f"{_time(entry.createdAt)}    {actions[entry.action]}    {_credits(abs(entry.amount), full=full)}\n{reference}")
            continue
        row = _row(actions[entry.action], _credits(entry.amount, signed=True, full=full), None, _time(entry.createdAt))
        _details(layout, identify(row, "account.entry"), QCoreApplication.translate("ConsumerAccountDialog", "Reference") + "  " + reference)
    if holds:
        button = identify(_button(QCoreApplication.translate("ConsumerAccountDialog", "Temporary holds"), None, "quiet"), "account.holds")
        explanation = QCoreApplication.translate("ConsumerAccountDialog", "Holds and releases only affect available credits. See Usage for actual AI charges.")
        _details(layout, button, explanation + "\n\n" + "\n\n".join(holds))

def render_usage(
    layout: QVBoxLayout, usages: list[models.AiRequestResponse], next_cursor: str | None, *, full: bool,
) -> None:
    def debit(value: float) -> str:
        return _credits(-value, full=full).replace("-", "−")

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
        title = {
            "chat": QCoreApplication.translate("ConsumerAccountDialog", "Chat"),
            "embedding": QCoreApplication.translate("ConsumerAccountDialog", "Embedding"),
            "transcription": QCoreApplication.translate("ConsumerAccountDialog", "Voice input"),
            "title": QCoreApplication.translate("ConsumerAccountDialog", "Conversation title"),
        }[operation]
        charge = fsum(item.charged for item in items)
        row = _row(QCoreApplication.translate("ConsumerAccountDialog", "{name} × {n}").format(name=title, n=len(items)), debit(charge), None)
        rows = []
        for item in items:
            if item.billingBasis == "precharge":
                detail = QCoreApplication.translate("ConsumerAccountDialog", "No final usage received. Precharge retained.")
            elif operation == "transcription":
                detail = QCoreApplication.translate("ConsumerAccountDialog", "{n} seconds").format(
                    n=item.audioSeconds if item.audioSeconds is not None else "–"
                )
            else:
                tokens = " / ".join(str(n) if n is not None else "–" for n in (item.inputTokens, item.outputTokens))
                detail = QCoreApplication.translate("ConsumerAccountDialog", "Tokens in / out") + "  " + tokens
            if item.billingBasis == "estimated":
                detail = QCoreApplication.translate("ConsumerAccountDialog", "Estimated usage") + "    " + detail
            status = QCoreApplication.translate("ConsumerAccountDialog", "Interrupted") + "    " if item.outcome == "interrupted" else ""
            rows.append(
                f"{_time(item.acceptedAt)[11:]}    {debit(item.charged)}    " + status + detail
                + "\n" + QCoreApplication.translate("ConsumerAccountDialog", "Request ID   {id}").format(id=item.requestId)
            )
        _details(layout, identify(row, "account.usage-group"), "\n\n".join(rows))
