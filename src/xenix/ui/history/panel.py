from __future__ import annotations

import logging
import threading
import weakref
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPoint, QSize, Qt, Signal
from PySide6.QtGui import QAction, QCloseEvent, QFocusEvent, QIcon, QResizeEvent
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QProgressDialog,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from ..design import COLORS, GEOMETRY, apply_theme, style_button, style_list, style_menu, style_text
from ..dialogs import confirm_action, prompt_text, show_message, style_progress_dialog
from ..icons import EDIT_OUTLINE_ICON, icon, plus_icon
from ..semantic_identity import identify, identify_repeated_item

if TYPE_CHECKING:
    from ...services.agent.harness_service import AgentHarnessService


@dataclass(frozen=True)
class HistoryThreadSummary:
    id: int
    title: str | None
    project_id: int | None = None


class HistoryPort(Protocol):
    def list_threads(self) -> Sequence[HistoryThreadSummary]: ...

    def rename_thread(self, thread_id: int, title: str | None) -> HistoryThreadSummary: ...

    def move_thread_to_project(self, thread_id: int, project_id: int | None) -> None: ...

    def delete_thread(self, thread_id: int) -> None: ...

    def has_title_provider(self) -> bool: ...

    def generate_thread_title(self, thread_id: int) -> str: ...


TitleExecutor = Callable[
    [int, Callable[[str], None], Callable[[Exception], None]], None
]
_PROJECT_ROLE = Qt.ItemDataRole.UserRole + 1


class HarnessHistoryAdapter:
    """Production adapter keeping Agent Harness outside the widget contract."""

    def __init__(self, service: AgentHarnessService) -> None:
        self._service = service

    def list_threads(self) -> Sequence[HistoryThreadSummary]:
        return tuple(
            HistoryThreadSummary(id=thread.id, title=thread.title, project_id=thread.project_id)
            for thread in self._service.list_threads()
        )

    def rename_thread(self, thread_id: int, title: str | None) -> HistoryThreadSummary:
        snapshot = self._service.rename_thread(thread_id, title)
        return HistoryThreadSummary(id=snapshot.thread.id, title=snapshot.thread.title, project_id=snapshot.thread.project_id)

    def move_thread_to_project(self, thread_id: int, project_id: int | None) -> None:
        self._service.move_thread_to_project(thread_id, project_id)

    def delete_thread(self, thread_id: int) -> None:
        self._service.delete_thread(thread_id)

    def has_title_provider(self) -> bool:
        return self._service.has_thread_title_provider()

    def generate_thread_title(self, thread_id: int) -> str:
        return self._service.generate_thread_title(thread_id)


class _HistoryThreadRow(QWidget):
    def __init__(self, thread_id: int, title: str, parent: QWidget | None = None, *, nested: bool = False) -> None:
        super().__init__(parent)
        self._title = title
        self._label = QLabel(title, self)
        self._label.setTextFormat(Qt.TextFormat.PlainText)
        self._label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setContentsMargins(26 if nested else 9, 0, 8, 0)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._label)
        identify_repeated_item(
            self,
            role="main.history.thread-item",
            item_reference=str(thread_id),
        )

    def resizeEvent(self, event: QResizeEvent) -> None:
        width = self.contentsRect().width()
        self._label.setText(self._label.fontMetrics().elidedText(self._title, Qt.TextElideMode.ElideRight, width))
        super().resizeEvent(event)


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
    project_requested = Signal(int)
    project_analysis_requested = Signal(int)
    threads_changed = Signal()
    thread_project_changed = Signal(object, object)
    thread_deleted = Signal(object)
    _title_succeeded = Signal(int, str, str)
    _title_failed = Signal(int, str, str)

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
        self._title_executor = title_executor or self._run_title_in_thread
        self._threads: dict[int, HistoryThreadSummary] = {}
        self._projects: dict[int, str] = {}
        self._projects_active = False
        self._active_project: int | None = None
        self._selected_thread_id: int | None = None
        self._shutdown = False
        self._generation = 0
        self._active_title: tuple[int, int] | None = None
        self._title_progress: QProgressDialog | None = None

        self.setObjectName("historySidebar")
        apply_theme(self, background=COLORS.sidebar)
        self._new_button = QPushButton(self)
        self._new_button.setObjectName("newThreadButton")
        self._new_button.setIcon(icon(EDIT_OUTLINE_ICON, color=COLORS.on_action))
        style_button(self._new_button, "primary", align_left=True)
        self._new_button.clicked.connect(self._request_new_thread)
        project_header = QWidget(self)
        self._projects_button = QPushButton(project_header)
        self._projects_button.setCheckable(True)
        self._projects_button.setFixedHeight(28)
        style_button(self._projects_button, "quiet", compact=True, align_left=True)
        style_text(self._projects_button, "caption")
        self._projects_button.clicked.connect(self.projects_requested)
        self._add_project = _ProjectHoverAction(plus_icon(), project_header)
        self._add_project.clicked.connect(self.create_project_requested)
        identify(self._add_project, "workbench.navigation.create-project")
        self._list = QListWidget(self)
        self._list.setObjectName("historyList")
        style_list(self._list, transient_scrollbar=True, focus_item=True)
        self._list.itemClicked.connect(self._on_item_clicked)
        self._list.itemActivated.connect(self._on_item_activated)
        self._list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._list.customContextMenuRequested.connect(self._open_context_menu)
        identify(self, "main.history.panel")
        identify(self._new_button, "main.history.new-thread")
        identify(self._projects_button, "main.navigation.projects")
        identify(self._list, "main.history.thread-list")

        layout = QVBoxLayout(self)
        layout.setObjectName("historySidebarLayout")
        layout.setContentsMargins(12, 14, 12, 12)
        layout.setSpacing(GEOMETRY.micro_gap)
        layout.addWidget(self._new_button)
        layout.addSpacing(GEOMETRY.control_gap)
        project_controls = QHBoxLayout(project_header)
        project_controls.setContentsMargins(0, 0, 0, 0)
        project_controls.setSpacing(0)
        project_controls.addWidget(self._projects_button, 1)
        project_controls.addWidget(self._add_project)
        layout.addWidget(project_header)
        layout.addWidget(self._list, 1)
        self.setMinimumWidth(GEOMETRY.sidebar_min_width)
        self.setMaximumWidth(GEOMETRY.sidebar_max_width)
        self.retranslate_ui()

        self._title_succeeded.connect(self._finish_title)
        self._title_failed.connect(self._fail_title)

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
        if self._active_title is not None and self._active_title[1] not in self._threads:
            self._invalidate_title()
        self._selected_thread_id = requested if requested in self._threads else None
        self._render_threads()
        self.threads_changed.emit()

    def _render_threads(self) -> None:
        scrollbar = self._list.verticalScrollBar()
        scroll_position = scrollbar.value()
        self._list.clear()
        by_project: dict[int, list[HistoryThreadSummary]] = {project_id: [] for project_id in self._projects}
        independent: list[HistoryThreadSummary] = []
        for thread in self._threads.values():
            if thread.project_id is not None and thread.project_id in by_project:
                by_project[thread.project_id].append(thread)
            else:
                independent.append(thread)
        for project_id, title in self._projects.items():
            item = QListWidgetItem()
            item.setData(_PROJECT_ROLE, project_id)
            item.setData(Qt.ItemDataRole.AccessibleTextRole, title)
            item.setSizeHint(QSize(0, 32))
            layout = QHBoxLayout(row := QWidget(self._list))
            layout.setContentsMargins(0, 0, 0, 0)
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
                self._add_thread(thread, nested=True)
        if independent and self._projects:
            heading = QListWidgetItem()
            heading.setFlags(Qt.ItemFlag.NoItemFlags)
            heading.setData(Qt.ItemDataRole.AccessibleTextRole, self.tr("No project"))
            heading.setSizeHint(QSize(0, 34))
            label = QLabel(self.tr("No project"))
            style_text(label, "caption")
            label.setStyleSheet(f"color: {COLORS.muted};")
            label.setContentsMargins(1, 8, 0, 0)
            self._list.addItem(heading)
            self._list.setItemWidget(heading, label)
        for thread in independent:
            self._add_thread(thread)
        if self._selected_thread_id is not None and not self._projects_active:
            self._select_item(self._selected_thread_id)
        scrollbar.setValue(scroll_position)

    def _add_thread(self, summary: HistoryThreadSummary, *, nested: bool = False) -> None:
        title = summary.title or QCoreApplication.translate("MainWindow", "Untitled conversation")
        item = QListWidgetItem()
        item.setData(Qt.ItemDataRole.UserRole, summary.id)
        item.setData(Qt.ItemDataRole.AccessibleTextRole, title)
        item.setToolTip(title)
        self._list.addItem(item)
        row = _HistoryThreadRow(summary.id, title, self._list, nested=nested)
        item.setSizeHint(QSize(0, 32))
        self._list.setItemWidget(item, row)

    def _open_project_menu(self, project_id: int, position: QPoint) -> None:
        menu = QMenu(self)
        style_menu(menu)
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
        self._invalidate_title()

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        self.shutdown()
        super().closeEvent(event)

    def retranslate_ui(self) -> None:
        self._projects_button.setText(QCoreApplication.translate("MainWindow", "Projects"))
        new_conversation = QCoreApplication.translate("ProjectWorkspacePage", "New analysis")
        self._new_button.setText(new_conversation)
        self._new_button.setAccessibleName(new_conversation)
        self._add_project.setAccessibleName(QCoreApplication.translate("ProjectWorkspacePage", "New project"))
        self._add_project.setToolTip(self._add_project.accessibleName())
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
        item = self._list.itemAt(position)
        thread_id = self._thread_id(item)
        if thread_id is None:
            return
        menu = QMenu(self)
        style_menu(menu, submenu_space=True)
        rename = menu.addAction(QCoreApplication.translate("MainWindow", "Rename"))
        generate = menu.addAction(QCoreApplication.translate("MainWindow", "Generate title..."))
        source = self._threads[thread_id].project_id
        destinations: dict[QAction, int | None] = {}
        other_projects = [(key, name) for key, name in self._projects.items() if key != source]
        running = self._is_thread_running(thread_id)
        if other_projects:
            move = menu.addMenu(self.tr("Move to project"))
            style_menu(move)
            move.menuAction().setEnabled(not running)
            for project_id, name in other_projects:
                destinations[move.addAction(name.replace("&", "&&"))] = project_id
        if source is not None:
            remove = menu.addAction(self.tr("Remove from project"))
            remove.setEnabled(not running)
            destinations[remove] = None
        copy_id = menu.addAction(QCoreApplication.translate("MainWindow", "Copy thread ID"))
        delete = menu.addAction(QCoreApplication.translate("MainWindow", "Delete"))
        chosen = menu.exec(self._list.viewport().mapToGlobal(position))
        menu.deleteLater()
        if chosen is rename:
            self._rename(thread_id)
        elif chosen is generate:
            self._start_title(thread_id)
        elif chosen is not None and chosen in destinations:
            self._move_thread(thread_id, destinations[chosen])
        elif chosen is copy_id:
            QApplication.clipboard().setText(str(thread_id))
        elif chosen is delete:
            self._delete(thread_id)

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
        if self._active_title is not None and self._active_title[1] == thread_id:
            self._invalidate_title()
        was_selected = self._selected_thread_id == thread_id
        self._threads.pop(thread_id, None)
        self.refresh(None if was_selected else self._selected_thread_id)
        self.thread_deleted.emit(thread_id)

    def _start_title(self, thread_id: int) -> None:
        if self._shutdown or thread_id not in self._threads or self._active_title is not None:
            return
        if not self._port.has_title_provider():
            show_message(
                "info",
                self, QCoreApplication.translate("MainWindow", "Generate Thread Title"),
                QCoreApplication.translate("MainWindow", "Thread title model is not configured."),
            )
            return
        self._generation += 1
        generation = self._generation
        self._active_title = (generation, thread_id)
        self._show_title_progress()
        panel_ref = weakref.ref(self)

        def succeeded(title: str) -> None:
            panel = panel_ref()
            if panel is None:
                return
            try:
                if isValid(panel):
                    panel._title_succeeded.emit(generation, thread_id, title)
            except RuntimeError:
                return

        def failed(error: Exception) -> None:
            panel = panel_ref()
            if panel is None:
                return
            try:
                if isValid(panel):
                    panel._title_failed.emit(generation, thread_id, str(error))
            except RuntimeError:
                return

        try:
            self._title_executor(thread_id, succeeded, failed)
        except Exception as exc:
            logging.getLogger(__name__).exception("UI operation failed: %s", exc)
            self._close_title_progress()
            self._active_title = None
            show_message(
                "warning",
                self, QCoreApplication.translate("MainWindow", "Generate Thread Title"), str(exc)
            )

    def _run_title_in_thread(
        self, thread_id: int, succeeded: Callable[[str], None], failed: Callable[[Exception], None]
    ) -> None:
        def run() -> None:
            try:
                succeeded(self._port.generate_thread_title(thread_id))
            except Exception as exc:
                failed(exc)
        threading.Thread(target=run, name="xenix-thread-title-generation", daemon=True).start()

    def _finish_title(self, generation: int, thread_id: int, proposal: str) -> None:
        if not self._accept_title_result(generation, thread_id):
            return
        self._close_title_progress()
        title, accepted = prompt_text(
            self, QCoreApplication.translate("MainWindow", "Apply Generated Title"),
            QCoreApplication.translate("MainWindow", "Thread name"), text=proposal,
        )
        if not accepted:
            if self._active_title == (generation, thread_id):
                self._active_title = None
            return
        if not self._accept_title_result(generation, thread_id):
            return
        self._active_title = None
        try:
            renamed = self._port.rename_thread(thread_id, title.strip() or None)
        except Exception as exc:
            logging.getLogger(__name__).exception("UI operation failed: %s", exc)
            show_message(
                "warning",
                self, QCoreApplication.translate("MainWindow", "Generate Thread Title"), str(exc)
            )
            return
        self.refresh(renamed.id)

    def _fail_title(self, generation: int, thread_id: int, message: str) -> None:
        if not self._accept_title_result(generation, thread_id):
            return
        self._close_title_progress()
        self._active_title = None
        show_message(
                "warning",
            self, QCoreApplication.translate("MainWindow", "Generate Thread Title"), message
        )

    def _accept_title_result(self, generation: int, thread_id: int) -> bool:
        return not self._shutdown and self._active_title == (generation, thread_id) and thread_id in self._threads

    def _invalidate_title(self) -> None:
        self._generation += 1
        self._active_title = None
        self._close_title_progress()

    def _show_title_progress(self) -> None:
        self._close_title_progress()
        dialog = QProgressDialog(
            QCoreApplication.translate("MainWindow", "Generating thread title..."), "", 0, 0, self
        )
        dialog.setObjectName("threadTitleProgressDialog")
        dialog.setWindowTitle(QCoreApplication.translate("MainWindow", "Generate Thread Title"))
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setMinimumDuration(0)
        dialog.setCancelButton(None)
        style_progress_dialog(dialog)
        self._title_progress = dialog
        dialog.show()

    def _close_title_progress(self) -> None:
        if self._title_progress is None:
            return
        dialog = self._title_progress
        self._title_progress = None
        dialog.close()
        dialog.deleteLater()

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
