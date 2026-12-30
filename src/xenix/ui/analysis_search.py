"""The workbench's project and analysis finder."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QEvent, QObject, QPoint, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QFrame, QLabel, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout, QWidget

from .design import style_input, style_list, style_panel, style_text
from .icons import icon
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
        super().__init__(host, Qt.WindowType.Popup)
        self._host = host
        self._anchor = anchor
        self._align = align or anchor
        self._entries: list[SearchEntry] = []
        self._matches: list[SearchEntry] = []
        self.setFrameShape(QFrame.Shape.StyledPanel)
        style_panel(self)
        identify(self, "workbench.search.dropdown")

        self._query = QLineEdit(self)
        self._query.setClearButtonEnabled(True)
        style_input(self._query)
        identify(self._query, "workbench.search.query")
        self._listing = QListWidget(self)
        self._listing.setIconSize(QSize(16, 16))
        self._listing.setUniformItemSizes(True)
        self._listing.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        style_list(self._listing)
        identify(self._listing, "workbench.search.results")
        self._empty = QLabel(self)
        self._empty.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._empty.setContentsMargins(6, 4, 6, 4)
        style_text(self._empty, "caption")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(4)
        layout.addWidget(self._query)
        layout.addWidget(self._listing, 1)
        layout.addWidget(self._empty)
        self._query.textChanged.connect(self._populate)
        self._query.returnPressed.connect(self._choose_current)
        self._listing.itemClicked.connect(self._choose)
        self._listing.itemActivated.connect(self._choose)
        self._query.installEventFilter(self)
        self._listing.installEventFilter(self)
        self.retranslate_ui()

    def reveal(self, entries: list[SearchEntry]) -> None:
        if self.isVisible():
            self.close()
            return
        self._entries = entries
        with QSignalBlocker(self._query):
            self._query.clear()
        self._populate()
        self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay, False)
        self.show()
        self._query.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        # A press on the opener only closes the popup; replaying it would reopen it.
        if self._anchor.rect().contains(self._anchor.mapFromGlobal(event.globalPosition().toPoint())):
            self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)
        super().mousePressEvent(event)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.KeyPress and isinstance(event, QKeyEvent):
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

    def _populate(self) -> None:
        term = self._query.text().strip().casefold()
        current = self._listing.currentRow()
        selected = self._matches[current] if current >= 0 else None
        self._matches = [entry for entry in self._entries if term in f"{entry.title} {entry.project}".casefold()]
        self._listing.clear()
        for entry in self._matches:
            text = f"{entry.title}   ({entry.project})" if entry.project else entry.title
            item = QListWidgetItem(icon("ph.folder" if entry.kind == "project" else "ph.chat-text"), text, self._listing)
            item.setSizeHint(QSize(0, 32))
            item.setToolTip(text)
            item.setData(Qt.ItemDataRole.UserRole, (entry.kind, entry.id))
        self._listing.setVisible(bool(self._matches))
        self._empty.setVisible(not self._matches)
        self._place()
        if self._matches:
            self._listing.setCurrentRow(self._matches.index(selected) if selected in self._matches else 0)
            self._listing.scrollToItem(self._listing.currentItem())

    def _place(self) -> None:
        # Drop down below the search button, aligned with the start of its sidebar row.
        top = self._anchor.mapTo(self._host, QPoint(0, self._anchor.height() + 4)).y()
        width = min(460, self._host.width() - 24)
        start = self._align.mapTo(self._host, QPoint(0, 0)).x()
        left = min(max(start, 12), self._host.width() - width - 12)
        rows = self._listing.count()
        results_height = min(8, rows) * 32 + 2 if rows else self._empty.sizeHint().height()
        field_height = max(self._query.minimumHeight(), self._query.sizeHint().height())
        height = min(20 + field_height + results_height, self._host.height() - top - 12)
        origin = self._host.mapToGlobal(QPoint(left, top))
        self.setGeometry(origin.x(), origin.y(), width, height)

    def _choose_current(self) -> None:
        item = self._listing.currentItem()
        if item is not None:
            self._choose(item)

    def _choose(self, item: QListWidgetItem) -> None:
        if self.isVisible():
            kind, key = item.data(Qt.ItemDataRole.UserRole)
            self.close()
            self.entry_selected.emit(kind, key)
