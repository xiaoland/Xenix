"""Browse results, preview files, and follow recorded evidence in the workbench."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEvent, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QHideEvent, QShowEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from ..exceptions import NotFoundError, report_exception
from ..services.artifact_service import ResolvedArtifact
from ..services.audit_contracts import (
    AuditDetail, AuditMembership, AuditReader, AuditReference, AuditScope, AuditSummary,
    CatalogScope, OutputFilter, ThreadScope,
)
from .async_read import AsyncRead
from .motion import CatalogRows, PageStack, reveal
from .design import (
    COLORS,
    GEOMETRY,
    apply_theme,
    inspector_page_layout,
    style_button,
    style_input,
    style_table,
    style_text,
    new_combo,
)
from .icons import icon
from .result_detail_page import ResultDetailPage
from .semantic_identity import identify


class ResultsView(QWidget):
    task_requested = Signal(int, int)
    thread_requested = Signal(int)
    artifact_requested = Signal(str)
    dataset_requested = Signal(int)

    def __init__(
        self, *, service: AuditReader,
        preview: Callable[[AuditReference, int | None, int], QWidget | None],
        thread_id: int | None = None, parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        apply_theme(self, background=COLORS.subtle)
        identify(self, "workbench.results")
        self._service = service
        self._scope: AuditScope = ThreadScope(thread_id) if thread_id is not None else CatalogScope.EMPTY
        self._task_id: int | None = None
        self._open_single = False
        self._limit = 50
        self._items: list[AuditSummary] = []
        self._linked_artifact: ResolvedArtifact | None = None
        self._history: list[tuple[AuditReference, bool, bool, int]] = []
        self._restore_position: tuple[bool, bool, int] | None = None
        self._closed = False
        self._list_loading = False
        self._detail_loading = False
        self._list_read = AsyncRead(self)
        self._detail_read = AsyncRead(self)
        self._list_read.loaded.connect(self._on_list)
        self._detail_read.loaded.connect(self._on_detail)
        self._build_catalog()
        self._back = identify(QPushButton(self), "results.back")
        self._back.setIcon(icon("ph.arrow-left"))
        self._back.clicked.connect(self._go_back)
        for combo in (self._membership, self._category):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        for button in (self._refresh, self._more, self._back, self._clear_task):
            style_button(button, "quiet")
        style_button(self._back, "quiet", compact=True)
        self._detail_page = ResultDetailPage(preview, thread_id=thread_id, parent=self)
        self._detail_page.task_requested.connect(self.task_requested)
        self._detail_page.thread_requested.connect(self.thread_requested)
        self._detail_page.artifact_requested.connect(self.artifact_requested)
        self._detail_page.dataset_requested.connect(self.dataset_requested)
        self._detail_page.reference_requested.connect(self.focus_reference)
        self._view = PageStack(self)
        self._view.addWidget(self._catalog)
        self._view.addWidget(self._detail_page)
        self._view.currentChanged.connect(self._sync_view)
        top = QHBoxLayout()
        top.addWidget(self._back)
        top.addWidget(self._clear_task)
        top.addStretch(1)
        top.addWidget(self._refresh)
        layout = inspector_page_layout(self, inset=True)
        layout.addLayout(top)
        layout.addWidget(self._view, 1)
        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self.refresh)
        self._sync_catalog_controls()
        self.retranslate_ui()
        self._detail_page.clear()
        self._list.hide()

    @property
    def loading(self) -> bool:
        return self._list_loading or self._detail_loading

    def _build_catalog(self) -> None:
        self._category = new_combo(self)
        self._membership = identify(new_combo(self), "results.membership")
        self._search = QLineEdit(self)
        style_input(self._search)
        self._search.setClearButtonEnabled(True)
        self._catalog_state = QLabel(self)
        self._catalog_state.setWordWrap(True)
        style_text(self._catalog_state, "caption")
        self._refresh = QPushButton(self)
        self._refresh.clicked.connect(self.refresh)
        self._category.currentIndexChanged.connect(self._filter_changed)
        self._membership.currentIndexChanged.connect(self._filter_changed)
        self._search.textChanged.connect(self._filter_changed)
        self._list = identify(QTableWidget(0, 1, self), "results.list")
        style_table(self._list)
        self._rows = CatalogRows(self._list, self._catalog_state)
        self._list.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._list.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._list.horizontalHeader().hide()
        self._list.horizontalHeader().setStretchLastSection(True)
        self._list.verticalHeader().hide()
        self._list.verticalHeader().setDefaultSectionSize(GEOMETRY.inspector_record_height)
        self._list.itemClicked.connect(self._select)
        self._list.itemActivated.connect(self._select)
        self._more = QPushButton(self)
        self._more.clicked.connect(self._load_more)
        self._catalog = QWidget(self)
        catalog = inspector_page_layout(self._catalog)
        filters = QHBoxLayout()
        filters.setSpacing(GEOMETRY.control_gap)
        filters.addWidget(self._membership, 1)
        filters.addWidget(self._category, 1)
        catalog.addLayout(filters)
        catalog.addWidget(self._search)
        catalog.addWidget(self._catalog_state)
        self._clear_task = QPushButton(self)
        self._clear_task.clicked.connect(self._clear_task_filter)
        self._clear_task.hide()
        catalog.addWidget(self._list, 1)
        catalog.addWidget(self._more)
        catalog.addStretch()

    @property
    def _thread_id(self) -> int | None:
        return self._scope.thread_id if isinstance(self._scope, ThreadScope) else None

    def set_scope(self, scope: AuditScope) -> None:
        """切换到单一目录范围，同时清除上一范围的任务和筛选条件。"""
        if self._scope == scope:
            return
        self._scope = scope
        self._detail_page.thread_id = self._thread_id
        self._task_id = None
        with QSignalBlocker(self._membership), QSignalBlocker(self._category), QSignalBlocker(self._search):
            self._membership.setCurrentIndex(0)
            self._category.setCurrentIndex(0)
            self._search.clear()
        self._filter_changed(reset=True)

    def focus_task(self, task_id: int) -> None:
        self._task_id = task_id
        with QSignalBlocker(self._category), QSignalBlocker(self._search), QSignalBlocker(self._membership):
            self._membership.setCurrentIndex(0)
            self._category.setCurrentIndex(0)
            self._search.clear()
        self._filter_changed(reset=True, open_single=True)

    def show_artifact(self, artifact: ResolvedArtifact | None) -> None:
        if self._task_id is not None:
            self._clear_task_filter()
        self._history.clear()
        self._restore_position = None
        self._linked_artifact = artifact
        if artifact is None:
            self._detail_read.invalidate()
            self._detail_page.reference = None
            self._detail_loading = False
            self._detail_page.clear()
            self._detail_page.show_state(self.tr("This result is unavailable."))
            self._view.setCurrentWidget(self._detail_page)
            return
        self._open_reference(AuditReference(kind="artifact", id=artifact.artifact_id))

    def focus_reference(self, reference: AuditReference) -> None:
        if self._view.currentWidget() is self._detail_page and self._detail_page.reference and self._detail_page.reference != reference:
            self._history.append(
                (self._detail_page.reference, *self._detail_page.position())
            )
        self._open_reference(reference)

    def _open_reference(self, reference: AuditReference) -> None:
        self._view.setCurrentWidget(self._detail_page)
        self._load_detail(reference)
        self._sync_view(self._view.currentIndex())

    def _show_catalog(self, *, refresh: bool = True) -> None:
        self._history.clear()
        self._restore_position = None
        self._linked_artifact = None
        self._detail_read.invalidate()
        self._detail_loading = False
        self._view.setCurrentWidget(self._catalog)
        if refresh:
            self.refresh()

    def _sync_view(self, _index: int) -> None:
        browsing = self._view.currentWidget() is self._catalog
        self._back.setVisible(not browsing)
        if self._history:
            self._back.setText(self.tr("Back to result"))
        elif self._task_id is not None:
            self._back.setText(self.tr("Task results"))
        else:
            self._back.setText(self.tr("All results"))
        self._clear_task.setVisible(browsing and self._task_id is not None)
        self._membership.setVisible(self._thread_id is not None and self._task_id is None)

    def _sync_catalog_controls(self) -> None:
        has_scope = self._scope is not CatalogScope.EMPTY
        for control in (self._category, self._search, self._refresh):
            control.setVisible(has_scope)
        self._sync_view(self._view.currentIndex())

    def _clear_task_filter(self) -> None:
        self._task_id = None
        self._filter_changed()

    def _filter_changed(self, *_args: object, reset: bool = False, open_single: bool = False) -> None:
        self._show_catalog(refresh=False)
        self._open_single = open_single
        self._limit = 50
        self._detail_page.reference = None
        self._list_loading = False
        self._list_read.invalidate()
        self._more.hide()
        self._rows.begin_filter(reset=reset)
        if reset:
            self._items = []
            self._list.hide()
        self._detail_page.clear()
        self._sync_catalog_controls()
        self.refresh()

    def refresh(self) -> None:
        if self._closed or not self.isVisible():
            return
        if self._view.currentWidget() is self._detail_page:
            if self._detail_page.reference is not None:
                self._load_detail(self._detail_page.reference)
            return
        if self._list_loading:
            return
        category, search, limit = self._category.currentData() or "", self._search.text(), self._limit + 1
        scope, task_id = self._scope, self._task_id
        if scope is CatalogScope.EMPTY:
            self._catalog_state.setText(self.tr("Open a conversation to see its results."))
            return
        membership: AuditMembership | None = None
        if isinstance(scope, ThreadScope) and task_id is None:
            membership = self._membership.currentData()
        filters = OutputFilter(category=category, search=search, task_id=task_id, membership=membership)
        self._list_read.submit(lambda: self._service.list_outputs(scope, filters=filters, limit=limit))
        if not self._catalog_state.text():
            self._catalog_state.setText(self.tr("Loading results…"))
        self._list_loading = True

    def _on_list(self, result: list[AuditSummary] | Exception) -> None:
        self._list_loading = False
        filtering = self._rows.end_filter(failed=isinstance(result, Exception))
        if isinstance(result, Exception):
            if filtering:
                self._items = []
            self._catalog_state.setText(self.tr("Results could not be loaded. Retry with Refresh."))
            self._list.setVisible(self._list.rowCount() > 0)
            self._timer.stop()
            report_exception(result)
            return
        if self.isVisible() and not self._timer.isActive():
            self._timer.start()
        previous = self._items
        self._items = result[: self._limit]
        self._more.setVisible(len(result) > self._limit)
        self._render_catalog_rows(filtering=filtering)
        filtered = bool(self._category.currentData() or self._search.text().strip() or self._task_id is not None)
        if self._items:
            self._catalog_state.setText(self.tr("Showing %n result(s)", "", len(self._items)))
        elif filtered:
            self._catalog_state.setText(self.tr("No matching results"))
        elif self._thread_id is not None and self._membership.currentData() == "referenced":
            self._catalog_state.setText(self.tr("No referenced results in this conversation."))
        else:
            self._catalog_state.setText(self.tr("No results yet."))
        if filtering:
            if self._items:
                self._rows.show_changes({
                    i for i, item in enumerate(self._items)
                    if i >= len(previous) or previous[i].reference != item.reference
                })
            elif previous:
                reveal(self._catalog_state)
        if self._open_single:
            self._open_single = False
            if len(result) == 1 and self._view.currentWidget() is self._catalog:
                self.focus_reference(self._items[0].reference)

    def _render_catalog_rows(self, *, filtering: bool) -> None:
        active = self._list.currentItem()
        selected_reference = self._detail_page.reference if self._view.currentWidget() is self._detail_page else (
            active.data(Qt.ItemDataRole.UserRole) if active is not None else self._detail_page.reference
        )
        scrollbar = self._list.verticalScrollBar()
        scroll_position = scrollbar.value()
        blocker = QSignalBlocker(self._list)
        self._list.setRowCount(len(self._items))
        self._list.setVisible(bool(self._items))
        selected = 0
        for index, item in enumerate(self._items):
            text = f"{item.title}\n{self._category_label(item.category)}  {item.created_at.astimezone():%m-%d %H:%M}"
            row = QTableWidgetItem(text)
            row.setData(Qt.ItemDataRole.UserRole, item.reference)
            row.setToolTip(item.title)
            self._list.setItem(index, 0, row)
            if item.reference == selected_reference:
                selected = index
        if self._items:
            self._list.selectRow(selected)
            if not filtering:
                scrollbar.setValue(scroll_position)
        blocker.unblock()

    def _select(self, item: QTableWidgetItem) -> None:
        self.focus_reference(self._items[item.row()].reference)

    def _load_detail(self, reference: AuditReference) -> None:
        if self._detail_loading and reference == self._detail_page.reference:
            return
        if self._detail_page.reference != reference:
            self._detail_page.reference = reference
            self._detail_page.clear()
            self._detail_page.show_state(self.tr("Loading recorded evidence…"))
        thread_id = self._thread_id
        self._detail_loading = True
        self._detail_read.submit(lambda: self._service.get_detail(reference, thread_id=thread_id))

    def _on_detail(self, result: AuditDetail | Exception) -> None:
        self._detail_loading = False
        if isinstance(result, Exception):
            self._detail_page.show_state(self.tr("Evidence could not be loaded. Retry with Refresh."))
            self._timer.stop()
            artifact = self._linked_artifact
            if artifact is not None and self._detail_page.reference == AuditReference(kind="artifact", id=artifact.artifact_id):
                self._detail_page.show_artifact_metadata(artifact)
                if isinstance(result, NotFoundError):
                    self._detail_page.show_state(self.tr("No recorded evidence is available for this result."))
                    return
            report_exception(result)
            return
        if self.isVisible() and not self._timer.isActive():
            self._timer.start()
        self._detail_page.show_detail(result)
        if self._restore_position is not None:
            evidence, raw, position = self._restore_position
            self._restore_position = None
            self._detail_page.restore_expansion(evidence, raw)
            reference = self._detail_page.reference

            def restore_scroll() -> None:
                if not self._closed and self._detail_page.reference == reference:
                    self._detail_page.verticalScrollBar().setValue(position)

            QTimer.singleShot(0, self, restore_scroll)

    def _go_back(self) -> None:
        if self._history:
            reference, evidence, raw, position = self._history.pop()
            self._restore_position = (evidence, raw, position)
            self._open_reference(reference)
        else:
            self._show_catalog()

    def _load_more(self) -> None:
        self._limit += 50
        self.refresh()

    def _category_label(self, category: str) -> str:
        return {
            "dataset": self.tr("Dataset"),
            "model": self.tr("Model"),
            "chart": self.tr("Chart"),
            "report": self.tr("Report"),
            "application": self.tr("Application result"),
            "artifact": self.tr("Other output"),
        }.get(category, category)

    def retranslate_ui(self) -> None:
        category = self._category.currentData()
        with QSignalBlocker(self._category):
            self._category.clear()
            self._category.addItem(self.tr("All types"), "")
            for value in ("dataset", "model", "chart", "report", "application", "artifact"):
                self._category.addItem(self._category_label(value), value)
            self._category.setCurrentIndex(max(0, self._category.findData(category)))
        membership = self._membership.currentData()
        with QSignalBlocker(self._membership):
            self._membership.clear()
            self._membership.addItem(self.tr("Generated here"), "generated")
            self._membership.addItem(self.tr("Referenced"), "referenced")
            self._membership.setCurrentIndex(max(0, self._membership.findData(membership)))
        self._search.setPlaceholderText(self.tr("Search results"))
        for button, label in (
            (self._refresh, self.tr("Refresh")),
            (self._more, self.tr("Load more")),
            (self._clear_task, self.tr("Clear task filter")),
        ):
            button.setText(label)
        self._sync_view(self._view.currentIndex())
        self._detail_page.retranslate_ui()

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.refresh()

    def hideEvent(self, event: QHideEvent) -> None:
        self._timer.stop()
        self._list_read.invalidate()
        self._detail_read.invalidate()
        self._list_loading = self._detail_loading = False
        super().hideEvent(event)

    def shutdown(self) -> None:
        self._closed = True
        self._timer.stop()
        self._list_read.shutdown()
        self._detail_read.shutdown()
