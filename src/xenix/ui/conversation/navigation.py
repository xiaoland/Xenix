"""Conversation navigation anchored above the composer."""

from __future__ import annotations

from datetime import datetime, timezone

from PySide6.QtCore import QPoint, QSize, Qt, Signal
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QToolButton, QWidget

from ..design import COLORS
from ..icons import icon
from ..semantic_identity import identify


class ConversationNavigation(QFrame):
    requested = Signal()
    selected = Signal(str)
    reply = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("conversationNavigation")
        self.setStyleSheet(f"""
            #conversationNavigation {{ background:{COLORS.surface}; border:1px solid {COLORS.control_stroke}; border-radius:15px; }}
            QToolButton {{ border:0; border-radius:12px; background:transparent; }}
            QToolButton:hover, QToolButton:focus {{ background:{COLORS.button_neutral_hover}; }}
        """)
        row = QHBoxLayout(self)
        row.setContentsMargins(3, 2, 3, 2)
        row.setSpacing(1)
        self.outline = identify(QToolButton(self), "chat.timeline.outline")
        self.start = identify(QToolButton(self), "chat.timeline.reply-start")
        divider = QFrame(self)
        divider.setFixedSize(1, 13)
        divider.setStyleSheet(f"background:{COLORS.control_stroke}")
        for button, glyph in ((self.outline, "mdi6.sort-variant"), (self.start, "ph.arrow-line-up")):
            button.setFixedSize(26, 26)
            button.setIcon(icon(glyph, color=COLORS.ink))
            button.setIconSize(QSize(16, 16))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
        row.addWidget(self.outline)
        row.addWidget(divider)
        row.addWidget(self.start)
        self.setFixedSize(row.sizeHint())
        self.popup = QListWidget(self)
        self.popup.setWindowFlags(Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.popup.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.popup.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.popup.setStyleSheet(f"""
            QListWidget {{ background:{COLORS.surface}; padding:4px; border:1px solid {COLORS.control_stroke}; border-radius:8px; outline:none; }}
            QListWidget::item:selected {{ background:transparent; }}
            QListWidget::item:hover {{ background:{COLORS.button_neutral}; border-radius:4px; }}
        """)
        self.popup.itemClicked.connect(self._select)
        self.popup.itemActivated.connect(self._select)
        self.outline.clicked.connect(self.requested)
        self.start.clicked.connect(self.reply)
        self.hide()

    def retranslate_ui(self) -> None:
        for button, label in ((self.outline, self.tr("Conversation outline")), (self.start, self.tr("Jump to start of reply"))):
            button.setAccessibleName(label)
            button.setToolTip(label)

    def _age(self, created: datetime | None) -> str:
        if created is None:
            return ""
        if created.tzinfo is None:  # SQLite stores UTC without the offset
            created = created.replace(tzinfo=timezone.utc)
        minutes = int((datetime.now(timezone.utc) - created).total_seconds() // 60)
        if minutes < 1:
            return self.tr("Just now")
        if minutes < 60:
            return self.tr("{count}m ago").format(count=minutes)
        if minutes < 1440:
            return self.tr("{count}h ago").format(count=minutes // 60)
        return self.tr("{count}d ago").format(count=minutes // 1440)

    def show_outline(self, requests: list[tuple[str, str, datetime | None]], current: str) -> None:
        menu = self.popup
        menu.clear()
        metrics = menu.fontMetrics()
        bold = menu.font()
        bold.setBold(True)
        bold_metrics = QFontMetrics(bold)
        height = metrics.height() + 17
        width = min(354, self.x() + self.width(), max(
            bold_metrics.horizontalAdvance(title) + metrics.horizontalAdvance(self._age(date)) + 70
            for _, title, date in requests
        ))
        available = self.y() - 6
        menu.resize(width, min(available, height * min(10, len(requests)) + 10))
        for key, text, date in requests:
            item = QListWidgetItem(menu)
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setData(Qt.ItemDataRole.AccessibleTextRole, text)
            item.setSizeHint(QSize(0, height))
            row = QWidget()
            row.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            layout = QHBoxLayout(row)
            layout.setContentsMargins(9, 0, 9, 0)
            layout.setSpacing(16)
            age = QLabel(self._age(date))
            age.setStyleSheet(f"color:{COLORS.muted};font-size:12px")
            label = QLabel()
            label.setTextFormat(Qt.TextFormat.PlainText)
            active = key == current
            if active:
                label.setFont(bold)
            label.setStyleSheet(f"color:{COLORS.ink if active else COLORS.muted}")
            space = width - age.sizeHint().width() - 46
            if menu.height() < height * len(requests) + 10:
                space -= menu.verticalScrollBar().sizeHint().width()
            label.setText(label.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, space))
            if label.text() != text:
                item.setToolTip(text)
            layout.addWidget(label, 1)
            layout.addWidget(age)
            menu.setItemWidget(item, row)
            if active:
                menu.setCurrentItem(item)
        menu.move(self.mapToGlobal(QPoint(self.width() - menu.width(), -menu.height() - 6)))
        menu.show()
        menu.setFocus()
        if menu.currentItem():
            menu.scrollToItem(menu.currentItem())

    def _select(self, item: QListWidgetItem) -> None:
        self.popup.hide()
        self.selected.emit(item.data(Qt.ItemDataRole.UserRole))
