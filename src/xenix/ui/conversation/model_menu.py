"""Two-line model choices for the composer and the full model catalog."""

from PySide6.QtCore import QCoreApplication, QEvent, QModelIndex, QPersistentModelIndex, QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter
from PySide6.QtWidgets import (
    QDialog, QLabel, QListWidget, QListWidgetItem, QStyle, QStyledItemDelegate, QStyleOptionViewItem,
    QVBoxLayout, QWidget,
)

from ...resources import package_resource_path
from ...services.ai_providers import ModelDisplay
from ..design import COLORS, GEOMETRY, apply_theme, style_text, text_font
from ..icons import icon
from ..semantic_identity import identify

PRICE = Qt.ItemDataRole.UserRole + 1
DESCRIPTION = PRICE + 1
CURRENT = DESCRIPTION + 1


def accessible_model(label: str, level: int) -> str:
    return QCoreApplication.translate("ModelCatalog", "{name}, price level {level} of 5").format(name=label, level=level)


def model_icon(name: str) -> QIcon:
    if name in {"deepseek", "qwen"}:
        return QIcon(str(package_resource_path("models", name + ".svg")))
    return icon("ph.sparkle")


class ModelRows(QStyledItemDelegate):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._check = icon("ph.check-bold", color=COLORS.ink)
        self._coin = icon("ph.coin-fill")
        self._next = icon("ph.caret-right")

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex) -> QSize:
        height = 54 if index.data(PRICE) else 38
        if index.data(DESCRIPTION):
            height += 22
        return QSize(244, height)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex) -> None:
        painter.save()
        rect = option.rect
        if option.state & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(COLORS.subtle))
            radius = GEOMETRY.control_radius
            painter.drawRoundedRect(rect.adjusted(2, 1, -2, -1), radius, radius)
        left = rect.left() + 13
        y = rect.top() + 9
        logo = index.data(Qt.ItemDataRole.DecorationRole)
        if logo:
            logo.paint(painter, QRect(left, y + 1, 26, 26))
            left += 40
        width = rect.right() - left - 34
        text = str(index.data())
        name = text_font(QFont(option.font), "heading", weight=QFont.Weight.Normal)
        painter.setFont(name)
        painter.setPen(QColor(COLORS.ink))
        painter.drawText(QRect(left, y, width, 20), Qt.AlignmentFlag.AlignVCenter,
                         QFontMetrics(name).elidedText(text, Qt.TextElideMode.ElideRight, width))
        if level := index.data(PRICE):
            for i in range(level):
                self._coin.paint(painter, QRect(left + 17 * i, y + 21, 15, 15))
        if description := index.data(DESCRIPTION):
            painter.setFont(option.font)
            painter.setPen(QColor(COLORS.muted))
            painter.drawText(QRect(left, y + 39, width, 20), Qt.AlignmentFlag.AlignVCenter,
                             option.fontMetrics.elidedText(description, Qt.TextElideMode.ElideRight, width))
        if index.data(CURRENT) or not level:
            symbol = self._check if level else self._next
            symbol.paint(painter, QRect(rect.right() - 27, y + 2, 16, 16))
        painter.restore()


class ModelCatalog(QDialog):
    def __init__(
        self, parent: QWidget, options: list[tuple[str, str]], details: dict[str, ModelDisplay], current: str,
    ) -> None:
        super().__init__(parent)
        identify(self, "chat.models.catalog")
        apply_theme(self)
        self.listing = identify(QListWidget(), "chat.models.options")
        self.listing.setFrameShape(QListWidget.Shape.NoFrame)
        self.listing.setMouseTracking(True)
        self.listing.setItemDelegate(ModelRows(self.listing))
        self.listing.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.listing.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for key, label in options:
            detail = details[key]
            row = QListWidgetItem(model_icon(detail.icon), label, self.listing)
            row.setData(Qt.ItemDataRole.UserRole, key)
            row.setData(PRICE, detail.price_level)
            row.setData(DESCRIPTION, detail.description)
            row.setData(CURRENT, key == current)
            row.setToolTip(detail.description)
            if key == current:
                self.listing.setCurrentItem(row)
        self.listing.itemClicked.connect(self.accept)
        self.listing.itemActivated.connect(self.accept)
        self._hint = QLabel()
        style_text(self._hint, "caption")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 16)
        layout.addWidget(self.listing)
        layout.addWidget(self._hint)
        self._hint.setIndent(13)
        self._translate()
        self.resize(456, min(len(options), 6) * self.listing.sizeHintForRow(0) + 62)

    def _translate(self) -> None:
        self.setWindowTitle(self.tr("All models"))
        self._hint.setText(self.tr("More coins mean a higher relative price."))
        for i in range(self.listing.count()):
            row = self.listing.item(i)
            row.setData(Qt.ItemDataRole.AccessibleTextRole,
                        f"{accessible_model(row.text(), row.data(PRICE))}, {row.data(DESCRIPTION)}")

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            self._translate()
