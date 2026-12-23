"""The workbench's in-window project and analysis finder."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import (
    QEasingCurve, QEvent, QObject, QPoint, QPropertyAnimation, QRect, QSignalBlocker, QSize, Qt, Signal,
)
from PySide6.QtGui import QColor, QHideEvent, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import (
    QApplication, QFrame, QGraphicsDropShadowEffect, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QSizePolicy, QVBoxLayout, QWidget,
)
from shiboken6 import isValid

from .design import style_input, style_list, style_panel, style_text
from .icons import icon
from . import motion
from .motion import FilteredRows, reveal
from .semantic_identity import identify


@dataclass(frozen=True)
class SearchEntry:
    kind: str
    id: int
    title: str
    project: str = ""


class AnalysisSearch(QFrame):
    entry_selected = Signal(str, int)

    def __init__(self, host: QWidget, anchor: QWidget, *, align: QWidget | None = None) -> None:
        super().__init__(host)
        self._expand = QPropertyAnimation(self, b"geometry", self)
        self._expand.finished.connect(self._settle)
        self._closing = False
        self._matches: list[SearchEntry] = []
        self._host = host
        self._anchor = anchor
        self._align = align or anchor
        self._entries: list[SearchEntry] = []
        self._previous_focus: QWidget | None = None
        self.setFrameShape(QFrame.Shape.StyledPanel)
        style_panel(self)
        identify(self, "workbench.search.dropdown")
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(22)
        shadow.setOffset(0, 5)
        shadow.setColor(QColor(0, 0, 0, 40))
        self.setGraphicsEffect(shadow)

        # Keep the field and the results laid out at their destination size.
        # Only the frame clips them while its bottom edge moves.
        self._body = QWidget(self)
        self._query = QLineEdit(self._body)
        self._query.setClearButtonEnabled(True)
        style_input(self._query)
        identify(self._query, "workbench.search.query")
        self._listing = QListWidget(self._body)
        self._rows = FilteredRows(self._listing)
        self._listing.setIconSize(QSize(16, 16))
        self._listing.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self._listing.setUniformItemSizes(True)
        self._listing.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        style_list(self._listing, transient_scrollbar=True)
        identify(self._listing, "workbench.search.results")
        self._empty = QLabel(self._body)
        self._empty.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._empty.setContentsMargins(6, 4, 6, 4)
        style_text(self._empty, "caption")

        layout = QVBoxLayout(self._body)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(4)
        layout.addWidget(self._query)
        layout.addWidget(self._listing, 1)
        layout.addWidget(self._empty)
        self._query.textChanged.connect(self._populate)
        self._query.returnPressed.connect(self._choose_current)
        self._listing.itemClicked.connect(self._choose)
        self._listing.itemActivated.connect(self._choose)
        self.retranslate_ui()
        self.hide()

    def reveal(self, entries: list[SearchEntry]) -> None:
        if self.isVisible() and not self._closing:
            self.dismiss()
            return
        self._previous_focus = self.window().focusWidget()
        self._entries = entries
        self._expand.stop()
        self._set_closing(False)
        with QSignalBlocker(self._query):
            self._query.clear()
        self._populate(opening=True)
        self.raise_()
        self._query.setFocus(Qt.FocusReason.ShortcutFocusReason)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def dismiss(self, *, restore_focus: bool = True) -> None:
        if self._closing or not self.isVisible():
            return
        focus = self._previous_focus
        self._detach()
        self._set_closing(True)
        self._query.clearFocus()
        self._listing.clearFocus()
        if restore_focus and focus is not None and isValid(focus) and focus.isVisible() and focus.isEnabled():
            focus.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self._move_edge(QRect(self.x(), self.y(), self.width(), 0), 125)

    def _set_closing(self, closing: bool) -> None:
        self._closing = closing
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, closing)
        policy = Qt.FocusPolicy.NoFocus if closing else Qt.FocusPolicy.StrongFocus
        self._query.setFocusPolicy(policy)
        self._listing.setFocusPolicy(policy)

    def _detach(self) -> None:
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self._previous_focus = None

    def hideEvent(self, event: QHideEvent) -> None:
        self._expand.stop()
        self._detach()
        self.hide()
        super().hideEvent(event)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if kind == QEvent.Type.WindowDeactivate and watched is self.window():
            self.hide()
        elif kind in {QEvent.Type.Move, QEvent.Type.Resize} and watched in (self._host, self._anchor):
            self._reposition()
        elif kind == QEvent.Type.MouseButtonPress and isinstance(event, QMouseEvent):
            point = event.globalPosition().toPoint()
            if not self.rect().contains(self.mapFromGlobal(point)) and not self._anchor.rect().contains(
                self._anchor.mapFromGlobal(point)
            ):
                self.dismiss(restore_focus=False)
        elif kind == QEvent.Type.FocusIn and isinstance(watched, QWidget) and watched is not self._anchor:
            if watched is not self and not self.isAncestorOf(watched):
                self.dismiss(restore_focus=False)
        elif kind == QEvent.Type.KeyPress and isinstance(event, QKeyEvent):
            if event.key() == Qt.Key.Key_Escape:
                self.dismiss()
                return True
            # macOS does not activate a QListWidget row on Return.
            if watched is self._listing and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._choose_current()
                return True
            if watched is self._query and event.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                if count := self._listing.count():
                    step = 1 if event.key() == Qt.Key.Key_Down else -1
                    self._listing.setCurrentRow((self._listing.currentRow() + step) % count)
                return True
        return super().eventFilter(watched, event)

    def retranslate_ui(self) -> None:
        placeholder = self.tr("Search project or analysis title")
        self._query.setPlaceholderText(placeholder)
        self._query.setAccessibleName(placeholder)
        self._listing.setAccessibleName(self.tr("Search results"))
        self._empty.setText(self.tr("No matching analyses or projects."))

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)

    def _populate(self, *, opening: bool = False) -> None:
        term = self._query.text().strip().casefold()
        matches = [entry for entry in self._entries if term in f"{entry.title} {entry.project}".casefold()]
        if not opening and matches == self._matches:
            return
        current = self._listing.currentRow()
        selected = self._matches[current] if current >= 0 and not opening else None
        changed: set[int] = set()
        next_row = 0
        for row, entry in enumerate(matches):
            if entry == selected:
                next_row = row
            if row < len(self._matches) and self._matches[row] == entry:
                continue
            changed.add(row)
            item = self._listing.item(row)
            if item is None:
                item = QListWidgetItem(self._listing)
                item.setSizeHint(QSize(0, 32))
            item.setText(f"{entry.title}   ({entry.project})" if entry.project else entry.title)
            item.setToolTip(item.text())
            item.setIcon(icon("ph.folder" if entry.kind == "project" else "ph.chat-text"))
            item.setData(Qt.ItemDataRole.UserRole, (entry.kind, entry.id))
        while self._listing.count() > len(matches):
            self._listing.takeItem(self._listing.count() - 1)
        self._matches = matches
        self._listing.setVisible(bool(matches))
        self._empty.setVisible(not matches)
        self._reposition(170 if opening else 140)
        if matches:
            self._listing.setCurrentRow(next_row)
            self._listing.scrollToItem(self._listing.currentItem())
            self._rows.show_changes(set() if opening else changed)
        elif not opening:
            reveal(self._empty)

    def _reposition(self, ms: int = 0) -> None:
        # Drop down below the search button, aligned with the start of its sidebar row.
        center = self._anchor.mapTo(self._host, QPoint(0, self._anchor.height() + 4))
        width = min(460, self._host.width() - 24)
        start = self._align.mapTo(self._host, QPoint(0, 0)).x()
        left = min(max(start, 12), self._host.width() - width - 12)
        rows = self._listing.count()
        results_height = min(8, rows) * 32 + 2 if rows else self._empty.sizeHint().height()
        field_height = max(self._query.minimumHeight(), self._query.sizeHint().height())
        height = min(20 + field_height + results_height, self._host.height() - center.y() - 12)
        self._body.resize(width, height)
        self._move_edge(QRect(left, center.y(), width, height), ms)

    def _move_edge(self, target: QRect, limit: int) -> None:
        if self.isHidden():
            self.setGeometry(target.x(), target.y(), target.width(), 0)
            self.show()
        start = self.geometry()
        self._expand.stop()
        ms = motion.duration(self, limit) if start != target else 0
        if not ms:
            self.setGeometry(target)
            self._settle()
            return
        self._expand.setEasingCurve(QEasingCurve.Type.InQuad if self._closing else QEasingCurve.Type.OutCubic)
        self._expand.setDuration(ms)
        self._expand.setStartValue(start)
        self._expand.setEndValue(target)
        self._expand.start()

    def _settle(self) -> None:
        if self._closing:
            self.hide()

    def _choose_current(self) -> None:
        item = self._listing.currentItem()
        if item is not None:
            self._choose(item)

    def _choose(self, item: QListWidgetItem) -> None:
        if self.isVisible() and not self._closing:
            kind, key = item.data(Qt.ItemDataRole.UserRole)
            self.dismiss()
            self.entry_selected.emit(kind, key)
