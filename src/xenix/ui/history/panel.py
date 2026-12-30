from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from functools import partial

from PySide6.QtCore import QByteArray, QCoreApplication, QEvent, QMimeData, QObject, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QDrag,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDragMoveEvent,
    QDropEvent,
    QFocusEvent,
    QIcon,
    QResizeEvent,
    QTransform,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..design import COLORS, GEOMETRY, apply_theme, style_button, style_list, style_text
from ..dialogs import confirm_action, prompt_text, show_message
from .. import motion
from ..icons import EDIT_OUTLINE_ICON, icon, plus_icon, spinner_icon
from ..semantic_identity import identify, identify_repeated_item
from .contracts import HistoryPort, HistoryThreadSummary
from .title_generation import TitleExecutor, TitleGeneration


_PROJECT_ROLE = Qt.ItemDataRole.UserRole + 1
# Which sidebar section a row belongs to: "pinned", "independent" or "project:<id>".
_SECTION_ROLE = Qt.ItemDataRole.UserRole + 2
_THREAD_MIME = "application/x-xenix-conversation"
# Text in the list lines up with the navigation icons; conversations nested in a
# project line up with the project name, which sits where navigation labels start.
_ROW_INSET = 10
_NESTED_INSET = 28
_PROJECT_INSET = 3
_MARK_SPACING = 6
_UNREAD_DOT = 6
_FAILED_ICON = 14
_SPIN_STEP_MS = 90


class _HistoryList(QListWidget):
    """Conversation list whose rows can be dragged into a new place or section."""

    thread_dropped = Signal(int, int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        # The style's drop indicator is a coloured box; draw a plain ink line instead.
        self.setDropIndicatorShown(False)
        self._indicator = QFrame(self.viewport())
        self._indicator.setFixedHeight(2)
        self._indicator.setStyleSheet(f"background: {COLORS.ink}; border-radius: 1px;")
        self._indicator.hide()

    def startDrag(self, supportedActions: Qt.DropAction) -> None:
        item = self.currentItem()
        thread_id = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if not isinstance(thread_id, int):
            return
        mime = QMimeData()
        mime.setData(_THREAD_MIME, QByteArray(str(thread_id).encode()))
        drag = QDrag(self)
        drag.setMimeData(mime)
        row = self.itemWidget(item)
        if row is not None:
            pixmap = row.grab()
            drag.setPixmap(pixmap)
            size = pixmap.deviceIndependentSize()
            drag.setHotSpot(QPoint(int(size.width()) // 6, int(size.height()) // 2))
        drag.exec(Qt.DropAction.MoveAction)
        self._indicator.hide()

    def insertion_row(self, position: QPoint) -> int:
        item = self.itemAt(position)
        if item is None:
            return self.count()
        row = self.row(item)
        if item.data(_PROJECT_ROLE) is not None:
            return row + 1
        return row if position.y() < self.visualItemRect(item).center().y() else row + 1

    def _accepts(self, event: QDragMoveEvent | QDragEnterEvent | QDropEvent) -> bool:
        return event.source() is self and event.mimeData().hasFormat(_THREAD_MIME)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self._accepts(event):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        super().dragMoveEvent(event)  # keeps edge auto-scroll
        if not self._accepts(event):
            event.ignore()
            return
        event.acceptProposedAction()
        self._show_indicator(self.insertion_row(event.position().toPoint()))

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        self._indicator.hide()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        self._indicator.hide()
        if not self._accepts(event):
            event.ignore()
            return
        thread_id = int(bytes(event.mimeData().data(_THREAD_MIME).data()).decode())
        row = self.insertion_row(event.position().toPoint())
        # Never let Qt move the item itself: the panel re-renders from storage.
        event.setDropAction(Qt.DropAction.IgnoreAction)
        event.accept()
        self.thread_dropped.emit(thread_id, row)

    def _show_indicator(self, row: int) -> None:
        if self.count() == 0:
            self._indicator.hide()
            return
        if row < self.count():
            rect = self.visualItemRect(self.item(row))
            y = rect.top() - 1
        else:
            rect = self.visualItemRect(self.item(self.count() - 1))
            y = rect.bottom()
        section = self.item(max(0, min(row, self.count() - 1))).data(_SECTION_ROLE)
        inset = _NESTED_INSET if isinstance(section, str) and section.startswith("project:") else _ROW_INSET
        self._indicator.setGeometry(rect.left() + inset - 2, max(0, y), max(0, rect.width() - inset), 2)
        self._indicator.show()
        self._indicator.raise_()


class _HistoryThreadRow(QWidget):
    def __init__(self, thread_id: int, title: str, parent: QWidget | None = None, *, nested: bool = False) -> None:
        super().__init__(parent)
        self._title = title
        self._label = QLabel(title, self)
        self._label.setTextFormat(Qt.TextFormat.PlainText)
        self._label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setContentsMargins(_NESTED_INSET if nested else _ROW_INSET, 0, 8, 0)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(_MARK_SPACING)
        layout.addWidget(self._label)
        self._mark = QLabel(self)
        self._mark.hide()
        layout.addWidget(self._mark, 0, Qt.AlignmentFlag.AlignVCenter)
        self._spinner = spinner_icon().pixmap(_FAILED_ICON, _FAILED_ICON)
        self._angle = 0
        self._spin = QTimer(self)
        self._spin.setInterval(_SPIN_STEP_MS)
        self._spin.timeout.connect(self._turn)
        identify_repeated_item(
            self,
            role="main.history.thread-item",
            item_reference=str(thread_id),
        )

    def set_mark(self, *, failed: bool, unread: bool, running: bool = False) -> None:
        """Show at most one mark at the right end: working, then a failure, then unread."""
        self._mark.clear()
        self._mark.setStyleSheet("")
        self._spin.stop()
        if running:
            self._mark.setFixedSize(_FAILED_ICON, _FAILED_ICON)
            self._angle = 0
            self._mark.setPixmap(self._spinner)
            if motion.duration(self, _SPIN_STEP_MS):
                self._spin.start()
        elif failed:
            self._mark.setFixedSize(_FAILED_ICON, _FAILED_ICON)
            self._mark.setPixmap(icon("ph.warning-circle", color=COLORS.error).pixmap(_FAILED_ICON, _FAILED_ICON))
        elif unread:
            self._mark.setFixedSize(_UNREAD_DOT, _UNREAD_DOT)
            self._mark.setStyleSheet(f"background: {COLORS.ink}; border-radius: {_UNREAD_DOT // 2}px;")
        self._mark.setVisible(running or failed or unread)
        self._elide()

    def _turn(self) -> None:
        self._angle = (self._angle + 30) % 360
        turned = self._spinner.transformed(QTransform().rotate(self._angle), Qt.TransformationMode.SmoothTransformation)
        # Rotation grows the pixmap; keep its centre so the mark does not wobble.
        size = self._spinner.size()
        self._mark.setPixmap(turned.copy((turned.width() - size.width()) // 2, (turned.height() - size.height()) // 2, size.width(), size.height()))

    def resizeEvent(self, event: QResizeEvent) -> None:
        self._elide()
        super().resizeEvent(event)

    def _elide(self) -> None:
        width = self.contentsRect().width()
        if not self._mark.isHidden():
            width -= self._mark.width() + _MARK_SPACING
        self._label.setText(self._label.fontMetrics().elidedText(self._title, Qt.TextElideMode.ElideRight, width))


class _ProjectTitleButton(QPushButton):
    def __init__(self, title: str, parent: QWidget) -> None:
        super().__init__(title.replace("&", "&&"), parent)
        self._title = title
        self.setAccessibleName(title)
        self.setToolTip(title)
        self.setIcon(icon("ph.folder-simple"))
        self.setIconSize(QSize(16, 16))
        self.setFixedHeight(28)
        style_button(self, "quiet", compact=True, align_left=True, interaction_fill=False)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def resizeEvent(self, event: QResizeEvent) -> None:
        margins = 2 * (GEOMETRY.micro_gap + 1)
        width = event.size().width() - margins - self.iconSize().width() - GEOMETRY.micro_gap
        title = self.fontMetrics().elidedText(self._title, Qt.TextElideMode.ElideRight, width)
        self.setText(title.replace("&", "&&"))
        super().resizeEvent(event)


class _ProjectHoverAction(QPushButton):
    def __init__(self, glyph: QIcon, row: QWidget) -> None:
        super().__init__(row)
        self._glyph = glyph
        self._row_hovered = row.underMouse()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setIconSize(QSize(15, 15))
        self.setFixedSize(28, 28)
        style_button(self, "quiet", compact=True, interaction_fill=False)
        row.installEventFilter(self)
        self._show_glyph()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() in (QEvent.Type.Enter, QEvent.Type.Leave):
            self._row_hovered = event.type() == QEvent.Type.Enter
            self._show_glyph()
        return super().eventFilter(watched, event)

    def focusInEvent(self, event: QFocusEvent) -> None:
        super().focusInEvent(event)
        self.setIcon(self._glyph)

    def focusOutEvent(self, event: QFocusEvent) -> None:
        super().focusOutEvent(event)
        self._show_glyph()

    def _show_glyph(self) -> None:
        self.setIcon(self._glyph if self._row_hovered or self.hasFocus() else QIcon())


class HistoryPanel(QFrame):
    thread_open_requested = Signal(object)
    new_thread_requested = Signal()
    projects_requested = Signal()
    create_project_requested = Signal()
    create_project_for_thread_requested = Signal(int)
    project_requested = Signal(int)
    project_analysis_requested = Signal(int)
    threads_changed = Signal()
    thread_project_changed = Signal(object, object)
    thread_deleted = Signal(object)

    def __init__(
        self,
        port: HistoryPort,
        *,
        is_thread_running: Callable[[int], bool],
        title_executor: TitleExecutor | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._port = port
        self._is_thread_running = is_thread_running
        self._threads: dict[int, HistoryThreadSummary] = {}
        self._projects: dict[int, str] = {}
        self._projects_active = False
        self._active_project: int | None = None
        self._selected_thread_id: int | None = None
        self._shutdown = False
        self._title_generation = TitleGeneration(
            self, port, title_executor, lambda thread_id: thread_id in self._threads, self.refresh,
        )

        self.setObjectName("historySidebar")
        apply_theme(self, background=COLORS.sidebar)
        self._new_button = QPushButton(self)
        self._new_button.setObjectName("newThreadButton")
        self._new_button.setIcon(icon("ph.plus", color=COLORS.on_action))
        style_button(self._new_button, "primary")
        self._new_button.setFixedHeight(GEOMETRY.control_height)
        self._new_button.clicked.connect(self._request_new_thread)
        # The conversation list owns everything below the destinations, "Projects" heading included;
        # each render rebuilds the heading row with the list.
        self._projects_button: QPushButton | None = None
        self._add_project: QPushButton | None = None
        self._projects_row: QWidget | None = None
        self._list = _HistoryList(self)
        self._list.setObjectName("historyList")
        self._list.thread_dropped.connect(self._drop_thread)
        style_list(self._list, focus_item=True)
        self._list.itemClicked.connect(self._on_item_clicked)
        self._list.itemActivated.connect(self._on_item_activated)
        self._list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._list.customContextMenuRequested.connect(self._open_context_menu)
        identify(self, "main.history.panel")
        identify(self._new_button, "main.history.new-thread")
        identify(self._list, "main.history.thread-list")

        layout = QVBoxLayout(self)
        layout.setObjectName("historySidebarLayout")
        layout.setContentsMargins(12, 14, 12, 12)
        layout.setSpacing(GEOMETRY.micro_gap)
        self._top_row = QHBoxLayout()
        self._top_row.setSpacing(GEOMETRY.micro_gap + 2)
        self._top_row.addWidget(self._new_button, 1)
        layout.addLayout(self._top_row)
        layout.addSpacing(GEOMETRY.control_gap)
        self._navigation_end = layout.count()
        layout.addSpacing(GEOMETRY.control_gap)
        layout.addWidget(self._list, 1)
        self.setMinimumWidth(GEOMETRY.sidebar_min_width)
        self.setMaximumWidth(GEOMETRY.sidebar_max_width)
        self.retranslate_ui()


    def _add_projects_heading(self) -> None:
        """"Projects" is a list heading like "Pinned" and "No project" that also opens the overview."""
        title = QCoreApplication.translate("MainWindow", "Projects")
        heading = QListWidgetItem()
        heading.setFlags(Qt.ItemFlag.NoItemFlags)
        heading.setData(Qt.ItemDataRole.AccessibleTextRole, title)
        heading.setSizeHint(QSize(0, 34))
        row = QWidget(self._list)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(0)
        button = QPushButton(title, row)
        button.setCheckable(True)
        button.setChecked(self._projects_active and self._active_project is None)
        button.clicked.connect(self.projects_requested)
        identify(button, "main.navigation.projects")
        self._style_projects_heading(button)
        add = _ProjectHoverAction(plus_icon(), row)
        add.setAccessibleName(QCoreApplication.translate("ProjectWorkspacePage", "New project"))
        add.setToolTip(add.accessibleName())
        add.clicked.connect(self.create_project_requested)
        identify(add, "workbench.navigation.create-project")
        layout.addWidget(button, 1)
        layout.addWidget(add)
        self._projects_button, self._add_project, self._projects_row = button, add, row
        self._list.addItem(heading)
        self._list.setItemWidget(heading, row)

    @staticmethod
    def _style_projects_heading(button: QPushButton) -> None:
        style_button(button, "row", align_left=True, interaction_fill=False)
        style_text(button, "caption")
        button.setMinimumHeight(0)
        button.setFixedHeight(28)
        button.setStyleSheet(f"""
            QPushButton {{
                background-color: transparent;
                color: {COLORS.muted};
                border: 1px solid transparent;
                border-radius: {GEOMETRY.control_radius}px;
                padding: 2px 4px 0 {_ROW_INSET - 1}px;
                text-align: left;
            }}
            QPushButton:hover, QPushButton:checked {{ color: {COLORS.ink}; }}
            QPushButton:focus {{ border-color: {COLORS.focus}; }}
        """)

    @property
    def new_button(self) -> QPushButton:
        return self._new_button

    def install_navigation(
        self, *, search: QWidget, destinations: tuple[QWidget, ...], footer: tuple[QWidget, ...],
    ) -> None:
        """Place window-level actions: search beside 'new', destinations above the project-led list, settings last."""
        layout = self.layout()
        assert isinstance(layout, QVBoxLayout)
        self._top_row.addWidget(search)
        for offset, widget in enumerate(destinations):
            layout.insertWidget(self._navigation_end + offset, widget)
        self._navigation_end += len(destinations)
        for widget in footer:
            layout.addWidget(widget)

    @property
    def selected_thread_id(self) -> int | None:
        return self._selected_thread_id

    @property
    def threads(self) -> tuple[HistoryThreadSummary, ...]:
        return tuple(self._threads.values())

    def set_projects(self, projects: dict[int, str]) -> None:
        if self._projects != projects:
            self._projects = projects
            self._render_threads()

    def set_projects_active(self, active: bool, *, project_id: int | None = None) -> None:
        self._projects_active = active
        if self._projects_button is not None:
            self._projects_button.setChecked(active and project_id is None)
        if self._active_project != project_id:
            self._active_project = project_id
            self._render_threads()
        if active and project_id is None:
            self._list.clearSelection()
        elif not active and self._selected_thread_id is not None:
            self._select_item(self._selected_thread_id)

    def clear_active_thread(self) -> None:
        self._selected_thread_id = None
        self._list.clearSelection()

    @property
    def first_thread_id(self) -> int | None:
        return next(iter(self._threads), None)

    def refresh(self, selected_thread_id: int | None = None) -> None:
        if self._shutdown:
            return
        requested = selected_thread_id if selected_thread_id is not None else self._selected_thread_id
        summaries = tuple(self._port.list_threads())
        self._threads = {summary.id: summary for summary in summaries}
        if self._title_generation.active and self._title_generation.thread_id not in self._threads:
            self._title_generation.invalidate()
        self._selected_thread_id = requested if requested in self._threads else None
        self._render_threads()
        self.threads_changed.emit()

    def _render_threads(self) -> None:
        scrollbar = self._list.verticalScrollBar()
        scroll_position = scrollbar.value()
        if self._projects_row is not None:
            # Detach now so the rebuilt heading is the only one carrying its identity.
            self._projects_row.setParent(None)
            self._projects_row.deleteLater()
        self._list.clear()
        by_project: dict[int, list[HistoryThreadSummary]] = {project_id: [] for project_id in self._projects}
        pinned: list[HistoryThreadSummary] = []
        independent: list[HistoryThreadSummary] = []
        for thread in self._threads.values():
            if thread.pinned:
                pinned.append(thread)
            elif thread.project_id is not None and thread.project_id in by_project:
                by_project[thread.project_id].append(thread)
            else:
                independent.append(thread)
        if pinned:
            self._add_heading(self.tr("Pinned"), "pinned")
            for thread in pinned:
                self._add_thread(thread, "pinned")
        self._add_projects_heading()
        for project_id, title in self._projects.items():
            item = QListWidgetItem()
            item.setData(_PROJECT_ROLE, project_id)
            item.setData(_SECTION_ROLE, f"project:{project_id}")
            item.setData(Qt.ItemDataRole.AccessibleTextRole, title)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
            item.setSizeHint(QSize(0, 32))
            layout = QHBoxLayout(row := QWidget(self._list))
            layout.setContentsMargins(_PROJECT_INSET, 0, 0, 0)
            layout.setSpacing(0)
            name = _ProjectTitleButton(title, row)
            name.clicked.connect(lambda _checked, key=project_id: self.project_requested.emit(key))
            name.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            name.customContextMenuRequested.connect(
                lambda point, key=project_id, button=name: self._open_project_menu(key, button.mapToGlobal(point))
            )
            identify_repeated_item(name, role="main.history.project", item_reference=str(project_id))
            add = _ProjectHoverAction(icon(EDIT_OUTLINE_ICON), row)
            add.setAccessibleName(self.tr("New analysis in %1").replace("%1", title))
            add.setToolTip(add.accessibleName())
            identify_repeated_item(add, role="main.history.project-new-analysis", item_reference=str(project_id))
            add.clicked.connect(lambda _checked, key=project_id: self.project_analysis_requested.emit(key))
            layout.addWidget(name, 1)
            layout.addWidget(add)
            self._list.addItem(item)
            self._list.setItemWidget(item, row)
            if project_id == self._active_project:
                self._list.setCurrentItem(item)
            for thread in by_project[project_id]:
                self._add_thread(thread, f"project:{project_id}", nested=True)
        if independent:
            group = self.tr("No project") if self._projects else self.tr("Conversations")
            self._add_heading(group, "independent")
        for thread in independent:
            self._add_thread(thread, "independent")
        if self._selected_thread_id is not None and not self._projects_active:
            self._select_item(self._selected_thread_id)
        scrollbar.setValue(scroll_position)

    def _add_heading(self, text: str, section: str) -> None:
        heading = QListWidgetItem()
        heading.setFlags(Qt.ItemFlag.NoItemFlags)
        heading.setData(Qt.ItemDataRole.AccessibleTextRole, text)
        heading.setData(_SECTION_ROLE, section)
        heading.setSizeHint(QSize(0, 34))
        label = QLabel(text)
        style_text(label, "caption")
        label.setStyleSheet(f"color: {COLORS.muted};")
        label.setContentsMargins(_ROW_INSET, 8, 0, 0)
        self._list.addItem(heading)
        self._list.setItemWidget(heading, label)

    def _add_thread(
        self, summary: HistoryThreadSummary, section: str, *, nested: bool = False,
    ) -> None:
        title = summary.title or QCoreApplication.translate("MainWindow", "Untitled conversation")
        item = QListWidgetItem()
        item.setData(Qt.ItemDataRole.UserRole, summary.id)
        item.setData(_SECTION_ROLE, section)
        item.setData(Qt.ItemDataRole.AccessibleTextRole, title)
        self._list.addItem(item)
        row = _HistoryThreadRow(summary.id, title, self._list, nested=nested)
        item.setSizeHint(QSize(0, 32))
        self._list.setItemWidget(item, row)
        self._apply_mark(item, row, summary)

    def _apply_mark(self, item: QListWidgetItem, row: _HistoryThreadRow, summary: HistoryThreadSummary) -> None:
        title = summary.title or QCoreApplication.translate("MainWindow", "Untitled conversation")
        running = self._is_thread_running(summary.id)
        state = ""
        if running:
            state = self.tr("Working")
        elif summary.failed:
            state = self.tr("The last reply failed")
        elif summary.unread:
            state = self.tr("Unread")
        row.set_mark(failed=summary.failed, unread=summary.unread, running=running)
        # The row is transparent to the mouse, so the list item carries the tooltip.
        item.setToolTip(f"{title}\n{state}" if running or summary.failed else title)
        item.setData(Qt.ItemDataRole.AccessibleDescriptionRole, state)

    def sync_running(self) -> None:
        """Show or clear the working mark after a conversation starts or settles an answer."""
        for index in range(self._list.count()):
            item = self._list.item(index)
            row = self._list.itemWidget(item)
            thread_id = self._thread_id(item)
            summary = self._threads.get(thread_id) if thread_id is not None else None
            if isinstance(row, _HistoryThreadRow) and summary is not None:
                self._apply_mark(item, row, summary)

    def mark_read(self, thread_id: int) -> None:
        """Clear the unread mark in place; this can run inside the list's own click signal."""
        summary = self._threads.get(thread_id)
        if self._shutdown or summary is None or not summary.unread:
            return
        try:
            self._port.mark_thread_read(thread_id)
        except Exception as exc:
            logging.getLogger(__name__).exception("UI operation failed: %s", exc)
            return
        self._threads[thread_id] = summary = replace(summary, unread=False)
        for index in range(self._list.count()):
            item = self._list.item(index)
            row = self._list.itemWidget(item)
            if self._thread_id(item) == thread_id and isinstance(row, _HistoryThreadRow):
                self._apply_mark(item, row, summary)

    def record_turn_outcome(self, thread_id: int, *, failed: bool, unread: bool) -> None:
        if self._shutdown:
            return
        try:
            self._port.record_turn_outcome(thread_id, failed=failed, unread=unread)
        except Exception as exc:
            logging.getLogger(__name__).exception("UI operation failed: %s", exc)
            return
        self.refresh()

    def _drop_thread(self, thread_id: int, row: int) -> None:
        """Place a dragged conversation where it was dropped, changing pin or project to match the section."""
        if self._shutdown or thread_id not in self._threads:
            return
        section = self._section_at(row)
        if section is None:
            return
        kind, _, key = section.partition(":")
        project_id = int(key) if kind == "project" else None
        siblings = [
            key for index in range(self._list.count())
            if (key := self._list.item(index).data(Qt.ItemDataRole.UserRole)) != thread_id
            and isinstance(key, int) and self._list.item(index).data(_SECTION_ROLE) == section
        ]
        before = sum(
            1 for index in range(min(row, self._list.count()))
            if self._list.item(index).data(Qt.ItemDataRole.UserRole) in siblings
        )
        above = siblings[before - 1] if before > 0 else None
        below = siblings[before] if before < len(siblings) else None
        summary = self._threads[thread_id]
        try:
            if kind != "pinned" and summary.project_id != project_id:
                if self._is_thread_running(thread_id):
                    return
                self._port.move_thread_to_project(thread_id, project_id)
            if summary.pinned != (kind == "pinned"):
                self._port.set_thread_pinned(thread_id, kind == "pinned")
            self._port.reorder_thread(thread_id, above_id=above, below_id=below)
        except Exception as exc:
            logging.getLogger(__name__).exception("UI operation failed: %s", exc)
            show_message("warning", self, self.tr("Move conversation"), str(exc))
        self.refresh()
        if kind != "pinned" and summary.project_id != project_id:
            self.thread_project_changed.emit(thread_id, project_id)

    def _section_at(self, row: int) -> str | None:
        """The section a drop lands in: the row above it decides, or the first row for a drop at the top."""
        for index in (row - 1, row):
            if 0 <= index < self._list.count():
                section = self._list.item(index).data(_SECTION_ROLE)
                if isinstance(section, str):
                    return section
        return None

    def _open_project_menu(self, project_id: int, position: QPoint) -> None:
        menu = QMenu(self)
        action = menu.addAction(self.tr("Open project"))
        if menu.exec(position) is action:
            self.project_requested.emit(project_id)

    def open_thread(self, thread_id: int) -> None:
        if self._shutdown or thread_id not in self._threads:
            return
        self._selected_thread_id = thread_id
        self._select_item(thread_id)
        self.thread_open_requested.emit(thread_id)

    def shutdown(self) -> None:
        if self._shutdown:
            return
        self._shutdown = True
        self._title_generation.invalidate()

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        self.shutdown()
        super().closeEvent(event)

    def retranslate_ui(self) -> None:
        new_conversation = QCoreApplication.translate("ProjectWorkspacePage", "New analysis")
        self._new_button.setText(new_conversation)
        self._new_button.setAccessibleName(new_conversation)
        self._render_threads()

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        project_id = item.data(_PROJECT_ROLE)
        if project_id is not None:
            self.project_requested.emit(project_id)
            return
        thread_id = self._thread_id(item)
        if thread_id is not None:
            self.open_thread(thread_id)

    def _on_item_activated(self, item: QListWidgetItem) -> None:
        if self._list.hasFocus():
            self._on_item_clicked(item)

    def _request_new_thread(self) -> None:
        if not self._shutdown:
            self.new_thread_requested.emit()

    def _open_context_menu(self, position: QPoint) -> None:
        if self._shutdown:
            return
        thread_id = self._thread_id(self._list.itemAt(position))
        if thread_id is None:
            return
        menu, handlers = self._thread_menu(thread_id)
        chosen = menu.exec(self._list.viewport().mapToGlobal(position))
        menu.deleteLater()
        handler = handlers.get(chosen) if chosen is not None else None
        if handler is not None:
            handler()

    def _thread_menu(self, thread_id: int) -> tuple[QMenu, dict[QAction, Callable[[], None]]]:
        menu = QMenu(self)
        handlers: dict[QAction, Callable[[], None]] = {}
        pinned = self._threads[thread_id].pinned
        pin = menu.addAction(self.tr("Unpin") if pinned else self.tr("Pin"))
        handlers[pin] = lambda: self._set_pinned(thread_id, not pinned)
        menu.addSeparator()
        rename = menu.addAction(QCoreApplication.translate("MainWindow", "Rename"))
        handlers[rename] = lambda: self._rename(thread_id)
        generate = menu.addAction(QCoreApplication.translate("MainWindow", "Generate title..."))
        handlers[generate] = lambda: self._title_generation.start(thread_id)
        source = self._threads[thread_id].project_id
        other_projects = [(key, name) for key, name in self._projects.items() if key != source]
        running = self._is_thread_running(thread_id)
        # Always offered: with no project yet, the submenu still creates one for this conversation.
        move = menu.addMenu(self.tr("Move to project"))
        move.menuAction().setEnabled(not running)
        for project_id, name in other_projects:
            action = move.addAction(icon("ph.folder-simple"), name.replace("&", "&&"))
            handlers[action] = partial(self._move_thread, thread_id, project_id)
        if other_projects:
            move.addSeparator()
        create = move.addAction(plus_icon(), self.tr("Create project..."))
        handlers[create] = lambda: self.create_project_for_thread_requested.emit(thread_id)
        if source is not None:
            remove = menu.addAction(self.tr("Remove from project"))
            remove.setEnabled(not running)
            handlers[remove] = lambda: self._move_thread(thread_id, None)
        copy_id = menu.addAction(QCoreApplication.translate("MainWindow", "Copy thread ID"))
        handlers[copy_id] = lambda: QApplication.clipboard().setText(str(thread_id))
        menu.addSeparator()
        delete = menu.addAction(QCoreApplication.translate("MainWindow", "Delete"))
        handlers[delete] = lambda: self._delete(thread_id)
        return menu, handlers

    def move_thread(self, thread_id: int, project_id: int | None) -> None:
        self._move_thread(thread_id, project_id)

    def _set_pinned(self, thread_id: int, pinned: bool) -> None:
        if self._shutdown or thread_id not in self._threads:
            return
        try:
            self._port.set_thread_pinned(thread_id, pinned)
        except Exception as exc:
            logging.getLogger(__name__).exception("UI operation failed: %s", exc)
            show_message("warning", self, self.tr("Pin"), str(exc))
            return
        self.refresh()

    def _move_thread(self, thread_id: int, project_id: int | None) -> None:
        if self._shutdown or thread_id not in self._threads or self._is_thread_running(thread_id):
            return
        try:
            self._port.move_thread_to_project(thread_id, project_id)
        except Exception as exc:
            logging.getLogger(__name__).exception("UI operation failed: %s", exc)
            show_message("warning", self, self.tr("Move conversation"), str(exc))
            return
        self.refresh()
        self.thread_project_changed.emit(thread_id, project_id)

    def _rename(self, thread_id: int) -> None:
        if self._shutdown:
            return
        summary = self._threads.get(thread_id)
        if summary is None:
            return
        title, accepted = prompt_text(
            self, QCoreApplication.translate("MainWindow", "Rename Thread"),
            QCoreApplication.translate("MainWindow", "Thread name"),
            text=summary.title or QCoreApplication.translate("MainWindow", "Untitled conversation"),
        )
        if not accepted:
            return
        try:
            renamed = self._port.rename_thread(thread_id, title.strip() or None)
        except Exception as exc:
            logging.getLogger(__name__).exception("UI operation failed: %s", exc)
            show_message(
                "warning",
                self,
                QCoreApplication.translate("MainWindow", "Rename Thread"),
                str(exc),
            )
            return
        self.refresh(renamed.id)

    def _delete(self, thread_id: int) -> None:
        if self._shutdown:
            return
        if thread_id not in self._threads:
            return
        if self._is_thread_running(thread_id):
            show_message(
                "info",
                self, QCoreApplication.translate("MainWindow", "Delete Thread"),
                QCoreApplication.translate("MainWindow", "Stop the current run before deleting this thread."),
            )
            return
        title = self._threads[thread_id].title or QCoreApplication.translate(
            "MainWindow", "Untitled conversation"
        )
        if not confirm_action(
            self, QCoreApplication.translate("MainWindow", "Delete Thread"),
            QCoreApplication.translate(
                "MainWindow", 'Delete "{title}"? This action cannot be undone.'
            ).format(title=title),
            destructive=True,
        ):
            return
        try:
            self._port.delete_thread(thread_id)
        except Exception as exc:
            logging.getLogger(__name__).exception("UI operation failed: %s", exc)
            show_message(
                "warning",
                self,
                QCoreApplication.translate("MainWindow", "Delete Thread"),
                str(exc),
            )
            return
        if self._title_generation.active and self._title_generation.thread_id == thread_id:
            self._title_generation.invalidate()
        was_selected = self._selected_thread_id == thread_id
        self._threads.pop(thread_id, None)
        self.refresh(None if was_selected else self._selected_thread_id)
        self.thread_deleted.emit(thread_id)

    def _select_item(self, thread_id: int) -> None:
        for index in range(self._list.count()):
            item = self._list.item(index)
            if self._thread_id(item) == thread_id:
                self._list.setCurrentItem(item)
                return

    @staticmethod
    def _thread_id(item: QListWidgetItem | None) -> int | None:
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        return value if isinstance(value, int) else None
