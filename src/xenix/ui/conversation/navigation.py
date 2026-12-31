"""Conversation navigation anchored above the composer."""

from __future__ import annotations

from datetime import datetime, timezone

from PySide6.QtCore import QEvent, QObject, QPoint, QSize, Qt, Signal
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QToolButton, QWidget

import qtawesome as qta

from ..design import COLORS
from ..icons import icon
from ..semantic_identity import identify


class ConversationNavigation(QFrame):
    requested = Signal()
    selected = Signal(str)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("conversationNavigation")
        self.setStyleSheet(f"""
            #conversationNavigation {{ background:{COLORS.surface}; border:1px solid {COLORS.control_stroke}; border-radius:15px; }}
            QToolButton {{ border:0; border-radius:0; background:transparent; }}
            #outline, #solo {{ border-top-left-radius:14px; border-bottom-left-radius:14px; }}
            #jump, #solo {{ border-top-right-radius:14px; border-bottom-right-radius:14px; }}
            QToolButton:hover, QToolButton:pressed {{ background:{COLORS.button_neutral_hover}; }}
            QToolButton:focus {{ background:{COLORS.button_neutral}; }}
        """)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.outline = identify(QToolButton(self), "chat.timeline.outline")
        self.jump = identify(QToolButton(self), "chat.timeline.jump")
        self.outline.setObjectName("outline")
        self.jump.setObjectName("jump")
        self._divider = divider = QFrame(self)
        divider.setFixedSize(1, 13)
        divider.setStyleSheet(f"background:{COLORS.control_stroke}")
        for button, glyph in ((self.outline, "mdi6.sort-variant"), (self.jump, "ph.arrow-line-up")):
            button.setFixedSize(30, 28)
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            button.setIcon(icon(glyph, color=COLORS.ink))
            button.setIconSize(QSize(16, 16))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
        row.addWidget(self.outline)
        row.addWidget(divider, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.jump)
        self.setFixedSize(self.sizeHint())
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
        self._at_bottom = True
        self.running = False
        self._hovered = False
        self._spin = qta.Spin(self.jump, interval=40, step=15)
        self._loading = qta.icon("ri.loader-4-line", color=COLORS.ink, scale_factor=1.1, animation=self._spin)
        self.jump.installEventFilter(self)
        self.hide()

    def set_running(self, running: bool) -> None:
        if self.running != running:
            self.running = running
            self._sync_jump()
            self.retranslate_ui()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.jump:
            kind = event.type()
            if kind in (QEvent.Type.Enter, QEvent.Type.Leave, QEvent.Type.Hide, QEvent.Type.Show):
                self._hovered = kind == QEvent.Type.Enter
                self._sync_jump()
        return super().eventFilter(watched, event)

    def _sync_jump(self) -> None:
        if self.running and not self._hovered and self.jump.isVisible():
            self.jump.setIcon(self._loading)
            self._spin.start()
        else:
            self._spin.stop()
            up = self._at_bottom and not self.running
            self.jump.setIcon(icon("ph.arrow-line-up" if up else "ph.arrow-line-down", color=COLORS.ink))

    def retranslate_ui(self) -> None:
        label = self.tr("Conversation outline")
        self.outline.setAccessibleName(label)
        self.outline.setToolTip(label)
        label = self.tr("Previous message end") if self._at_bottom and not self.running else self.tr("Scroll to bottom")
        self.jump.setAccessibleName(label)
        self.jump.setToolTip(label)

    def update_position(self, *, has_questions: bool, at_bottom: bool) -> None:
        self.outline.setVisible(has_questions)
        self._divider.setVisible(has_questions)
        name = "jump" if has_questions else "solo"
        if self.jump.objectName() != name:
            self.jump.setObjectName(name)
            self.jump.style().unpolish(self.jump)
            self.jump.style().polish(self.jump)
        self.setVisible(has_questions or not at_bottom or self.running)
        self.setFixedSize(self.sizeHint())
        if self._at_bottom != at_bottom:
            self._at_bottom = at_bottom
            self._sync_jump()
            self.retranslate_ui()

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
