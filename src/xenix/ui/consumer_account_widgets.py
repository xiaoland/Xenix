"""Shared controls and labels for account pages."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

from PySide6.QtCore import QCoreApplication, QSize, Qt
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout,
)

from ..consumer_api import models
from .design import ButtonRole, TextRole, style_button, style_text
from .icons import icon
from .motion import reveal

WALLET, STORE, ORDERS, USAGE, SECURITY, METHODS, DEVICES, ENTRIES, VALIDITY = range(9)
CENTER = Qt.AlignmentFlag.AlignHCenter


def _time(value: str) -> str:
    return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M")


def _credits(value: float, *, signed: bool = False, full: bool = False) -> str:
    # The wallet stores millionths. Round only after summing the original amounts.
    amount = Decimal(str(value)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    if not full:
        amount = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if not amount:
        return "≈0" if value else "0"
    text = f"{amount:+,f}" if signed else f"{amount:,f}"
    return text.rstrip("0").rstrip(".")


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


def listing(*parts: str) -> str:
    """Join visible parts with the locale's comma; DESIGN.md forbids the middle dot as a separator."""
    return QCoreApplication.translate("ConsumerAccountDialog", ", ").join(part for part in parts if part)


def detailed(item: str, detail: str) -> str:
    return QCoreApplication.translate("ConsumerAccountDialog", "{item} ({detail})").format(item=item, detail=detail)


class _AccountRow(QPushButton):
    """A fixed-height row gets its size from the labels, not the empty button text."""

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        layout = self.layout()
        if layout is not None:
            hint.setHeight(max(48, layout.sizeHint().height()))
        return hint


def _row(title: str, value: str, action: Callable[[], None] | None, caption: str = "") -> QPushButton:
    button = _AccountRow()
    button.setAutoDefault(False)
    style_button(button, "quiet")
    if action is not None:
        button.clicked.connect(lambda: action())
    button.setAccessibleName(listing(title, caption, value))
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
    return button


def _details(layout: QVBoxLayout, button: QPushButton, text: str) -> None:
    detail = _label(text, "caption")
    detail.hide()
    button.setCheckable(True)
    button.toggled.connect(detail.setVisible)
    button.toggled.connect(lambda expanded: reveal(detail) if expanded else None)
    layout.addWidget(button)
    layout.addWidget(detail)
