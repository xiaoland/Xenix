"""Data, results, and provenance inside the analysis workspace."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Literal

import polars as pl
from PySide6.QtCore import QCoreApplication, QEvent, QRectF, QSize, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QPainter, QPaintEvent
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QTabBar,
    QSizePolicy, QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout, QWidget,
)

from ..exceptions import XenixError, report_exception
from ..services.agent.source_attachments import DatasetAttachmentInput
from ..services.artifact_service import ArtifactService, ResolvedArtifact, build_artifact_uri
from ..services.audit_contracts import AuditReference, AuditScope, AuditSummary
from ..services.audit_service import AuditQueryService
from ..services.dataset_service import DatasetService, RegisteredDatasetSummary
from .conversation.widgets.artifacts import load_artifact_preview_pixmap
from .motion import PageStack, TabIndicator
from .design import COLORS, GEOMETRY, apply_theme, style_button, style_scrollbar, style_table, style_text
from .icons import icon
from .job_center import JobCenterView
from .results_view import ResultsView
from .semantic_identity import identify, identify_repeated_item


InspectorMode = Literal["workspace", "attach", "background"]
RESULTS_TAB, DATA_TAB, TASKS_TAB = range(3)


class _ResultImage(QWidget):
    def __init__(self, uri: str, artifact: ResolvedArtifact, *, device_pixel_ratio: float) -> None:
        super().__init__()
        self.pixmap = load_artifact_preview_pixmap(
            lambda _uri: artifact, uri, available_width=440, device_pixel_ratio=device_pixel_ratio,
        )
        self.setAccessibleName(artifact.title)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def sizeHint(self) -> QSize:
        return self.pixmap.deviceIndependentSize().toSize()

    def heightForWidth(self, width: int) -> int:
        size = self.pixmap.deviceIndependentSize()
        return round(size.height() * min(1, width / max(1, size.width())))

    def paintEvent(self, _event: QPaintEvent) -> None:
        width = min(self.width(), self.pixmap.deviceIndependentSize().width())
        bounds = QRectF((self.width() - width) / 2, 0, width, self.heightForWidth(self.width()))
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(bounds, self.pixmap, QRectF(self.pixmap.rect()))


class WorkbenchInspector(QWidget):
    close_requested = Signal()
    open_file_requested = Signal(str)
    source_file_requested = Signal(str)
    dataset_selected = Signal(object)
    task_requested = Signal(int, int)
    task_results_requested = Signal(int, int)
    thread_requested = Signal(int)

    def __init__(
        self, audit: AuditQueryService, artifacts: ArtifactService, datasets: DatasetService,
        jobs_factory: Callable[[QWidget], JobCenterView],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._audit = audit
        self._artifacts = artifacts
        self._datasets = datasets
        self._thread_id: int | None = None
        self._project_id: int | None = None
        self.mode: InspectorMode = "workspace"
        self._source_id: int | None = None
        self._source_from_result = False
        self._data: dict[int, RegisteredDatasetSummary] = {}
        self._body: QVBoxLayout
        self._selecting = False
        self.setMinimumWidth(258)
        self.setMaximumWidth(440)
        apply_theme(self, background=COLORS.subtle)
        identify(self, "workbench.inspector")

        self._tabs = QTabBar(self)
        for _ in range(3):
            self._tabs.addTab("")
        self._tabs.setDrawBase(False)
        self._tabs.setUsesScrollButtons(False)
        self._tabs.setElideMode(Qt.TextElideMode.ElideNone)
        self._tabs.setExpanding(False)
        self._tabs.setStyleSheet(f"""
            QTabBar::tab {{ color: {COLORS.ink}; padding: 6px 4px; border: 2px solid transparent;
                border-radius: {GEOMETRY.control_radius}px; }}
            QTabBar::tab:selected {{ font-weight: 600; }}
            QTabBar::tab:hover {{ background: {COLORS.button_neutral_hover}; }}
            QTabBar::tab:focus {{ border-color: {COLORS.focus}; }}
        """)
        TabIndicator(self._tabs, COLORS.action)
        identify(self._tabs, "workbench.inspector.tabs")
        self._close = QToolButton(self)
        self._close.setIcon(icon("ph.x"))
        style_button(self._close, "quiet", compact=True)
        self._close.setFixedSize(28, 28)
        self._close.clicked.connect(self.close_requested)
        identify(self._close, "workbench.inspector.close")

        header = QHBoxLayout()
        header.setContentsMargins(12, 0, 12, 0)
        header.setSpacing(GEOMETRY.micro_gap)
        header.addWidget(self._tabs, 1)
        self._mode_heading = QLabel(self)
        style_text(self._mode_heading, "heading")
        self._mode_heading.hide()
        header.addWidget(self._mode_heading, 1)
        header.addWidget(self._close)
        self._header = QWidget(self)
        self._header.setMinimumHeight(56)
        self._header.setLayout(header)

        self._scroll = QScrollArea(self)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        style_scrollbar(self._scroll.verticalScrollBar(), transient=True)
        apply_theme(self._scroll.viewport(), background=COLORS.subtle)
        self._results_view = ResultsView(service=audit, preview=self._result_preview, parent=self)
        self._results_view.task_requested.connect(self.task_requested)
        self._results_view.thread_requested.connect(self.thread_requested)
        self._results_view.artifact_requested.connect(self.open_file_requested)
        self._results_view.dataset_requested.connect(lambda dataset_id: self.open_dataset(dataset_id, from_result=True))
        self._jobs_view = jobs_factory(self)
        self._jobs_view.output_requested.connect(self.task_results_requested)
        self._jobs_view.thread_requested.connect(self.thread_requested)
        self._content = PageStack(self)
        self._content.addWidget(self._scroll)
        self._content.addWidget(self._results_view)
        self._content.addWidget(self._jobs_view)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._header)
        layout.addWidget(self._content, 1)
        self._tabs.currentChanged.connect(self._select_tab)
        self.retranslate_ui()
        self._sync_tabs()

    def shutdown(self) -> None:
        self._results_view.shutdown()
        self._jobs_view.shutdown()

    def retranslate_ui(self) -> None:
        self._tabs.setTabText(RESULTS_TAB, self.tr("Results"))
        self._tabs.setTabText(DATA_TAB, self.tr("Data"))
        self._tabs.setTabText(TASKS_TAB, self.tr("Tasks"))
        self._tabs.setTabToolTip(TASKS_TAB, self.tr("Background tasks"))
        self._retranslate_mode()
        self.refresh(force=True)

    def _retranslate_mode(self) -> None:
        if self.mode == "attach":
            self._mode_heading.setText(QCoreApplication.translate("ChatComposer", "Select registered data"))
        elif self.mode == "background":
            self._mode_heading.setText(self.tr("Background tasks"))
        close = self.tr("Close panel")
        self._close.setAccessibleName(close)
        self._close.setToolTip(close)
        self.setMinimumWidth(max(258, self._header.minimumSizeHint().width()))

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)

    def set_context(
        self, *, thread_id: int | None, project_id: int | None, mode: InspectorMode = "workspace",
    ) -> None:
        if (thread_id, project_id, mode) == (self._thread_id, self._project_id, self.mode):
            return
        self.mode = mode
        self._thread_id = thread_id
        self._results_view.set_scope(thread_id, project_id)
        self._jobs_view.set_thread_id(thread_id)
        self._project_id = project_id
        self._source_id = None
        self._source_from_result = False
        self._sync_tabs()
        self.refresh()

    def _sync_tabs(self) -> None:
        workspace = self.mode == "workspace"
        self._tabs.setVisible(workspace)
        self._mode_heading.setVisible(not workspace)
        with QSignalBlocker(self._tabs):
            conversation = self._thread_id is not None
            self._tabs.setTabVisible(TASKS_TAB, conversation or self.mode == "background")
            if self.mode == "attach":
                self._tabs.setCurrentIndex(DATA_TAB)
            elif self.mode == "background":
                self._tabs.setCurrentIndex(TASKS_TAB)
            elif not self._tabs.isTabVisible(self._tabs.currentIndex()):
                self._tabs.setCurrentIndex(RESULTS_TAB)
        self._retranslate_mode()

    def _select_tab(self, _index: int) -> None:
        if not self._selecting:
            self._source_id = None
            self._source_from_result = False
            self.refresh()

    def _set_tab(self, index: int) -> None:
        self._selecting = True
        self._tabs.setCurrentIndex(index)
        self._selecting = False

    def show_data(self) -> None:
        self._set_tab(DATA_TAB)
        self._source_id = None
        self._source_from_result = False
        self.refresh(force=True)

    def has_attachable_data(self, *, thread_id: int | None, project_id: int | None) -> bool:
        if project_id is not None and self._datasets.list_workspace_datasets(project_id):
            return True
        return thread_id is not None and any(
            item.reference.kind == "dataset" for item in self._audit.list_outputs(AuditScope(thread_id=thread_id))
        )

    def show_task_results(self, task_id: int) -> None:
        self._set_tab(RESULTS_TAB)
        self._results_view.focus_task(task_id)
        self._content.setCurrentWidget(self._results_view)

    def show_task(self, task_id: int) -> None:
        self._set_tab(TASKS_TAB)
        self._jobs_view.focus_task(task_id)
        self._content.setCurrentWidget(self._jobs_view)

    def refresh_catalog(self) -> None:
        if self._tabs.currentIndex() == RESULTS_TAB:
            self._results_view.refresh()
        elif self._source_id is None:
            self.refresh()

    def show_artifact(self, uri: str) -> None:
        try:
            artifact = self._artifacts.resolve_uri(uri)
        except XenixError:
            artifact = None
        self._source_id = None
        self._source_from_result = False
        self._set_tab(RESULTS_TAB)
        self._content.setCurrentWidget(self._results_view)
        self._results_view.show_artifact(artifact)

    def refresh(self, *, force: bool = False) -> None:
        if self.isHidden() and not force:
            return
        if self._tabs.currentIndex() == RESULTS_TAB:
            self._content.setCurrentWidget(self._results_view)
            return
        if self._tabs.currentIndex() == TASKS_TAB:
            self._content.setCurrentWidget(self._jobs_view)
            return
        self._content.setCurrentWidget(self._scroll)
        self._reset_body()
        self._refresh_data()
        if self._source_id is None:
            self._data_list()
        else:
            self._source_detail(self._source_id)

    def _reset_body(self) -> None:
        previous = self._scroll.takeWidget()
        if previous is not None:
            previous.hide()
            previous.deleteLater()
        body = QWidget()
        apply_theme(body, background=COLORS.subtle)
        self._body = QVBoxLayout(body)
        self._body.setContentsMargins(15, 4, 15, 18)
        self._body.setSpacing(8)
        self._body.addStretch(1)
        self._scroll.setWidget(body)

    def _heading(self, title: str) -> None:
        label = QLabel(title)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        style_text(label, "heading")
        self._body.insertWidget(self._body.count() - 1, label)

    def _note(self, text: str) -> None:
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        style_text(label, "caption")
        self._body.insertWidget(self._body.count() - 1, label)

    def _button(
        self, text: str, action, *, glyph: str, key: str = "", reference: str = "", quiet: bool = False,
    ) -> QPushButton:
        button = QPushButton(text.replace("&", "&&"))
        button.setIcon(icon(glyph))
        button.setToolTip(text)
        style_button(button, "quiet" if quiet else "secondary", align_left=True)
        if reference:
            identify_repeated_item(button, role=key, item_reference=reference)
        elif key:
            identify(button, key)
        button.clicked.connect(action)
        self._body.insertWidget(self._body.count() - 1, button)
        return button

    def _thread_outputs(self) -> list[AuditSummary]:
        return self._audit.list_outputs(AuditScope(thread_id=self._thread_id))

    def _result_preview(self, reference: AuditReference, file_id: int | None, width: int) -> QWidget | None:
        if file_id is not None:
            uri = build_artifact_uri(file_id)
            try:
                artifact = self._artifacts.resolve_uri(uri)
            except XenixError:
                return None
            path = Path(artifact.absolute_path)
            if path.suffix.casefold() == ".csv":
                try:
                    return self._preview_table(pl.read_csv(path, n_rows=25), width)
                except (OSError, pl.exceptions.PolarsError):
                    pass
            elif (artifact.mime_type or "").startswith("image/") or path.suffix.casefold() in {".svg", ".png", ".jpg"}:
                preview = _ResultImage(uri, artifact, device_pixel_ratio=self.devicePixelRatioF())
                if not preview.pixmap.isNull():
                    return preview
            elif reference.kind != "dataset":
                return None
        if reference.kind == "dataset":
            try:
                return self._preview_table(self._datasets.preview_dataset(reference.id), width)
            except (OSError, XenixError, pl.exceptions.PolarsError):
                pass
        if file_id is not None:
            note = QLabel(self.tr("Preview unavailable. Open the original to view it."))
            note.setWordWrap(True)
            style_text(note, "caption")
            return note
        return None

    def _refresh_data(self) -> None:
        datasets = self._datasets.list_workspace_datasets(self._project_id) if self._project_id is not None else []
        self._data = {dataset.id: dataset for dataset in datasets}
        if self._thread_id is not None:
            for result in self._thread_outputs():
                dataset_id = result.reference.id
                if result.reference.kind == "dataset" and dataset_id not in self._data:
                    self._data[dataset_id] = self._datasets.registered_dataset_summary(dataset_id)

    def _data_list(self) -> None:
        if not self._data:
            self._note(self.tr("No data yet. Attach a CSV or Excel file to an analysis."))
        for dataset in self._data.values():
            self._button(
                dataset.name, lambda _checked, key=dataset.id: self.open_dataset(key),
                glyph="ph.table", key="workbench.inspector.dataset", reference=str(dataset.id),
            )

    def open_dataset(self, dataset_id: int, *, from_result: bool = False) -> None:
        self._source_id = dataset_id
        self._source_from_result = from_result
        self._set_tab(DATA_TAB)
        self.refresh(force=True)

    def _source_detail(self, dataset_id: int) -> None:
        if self._source_from_result:
            self._button(
                self.tr("Back to result"), lambda: self._tabs.setCurrentIndex(RESULTS_TAB),
                glyph="ph.arrow-left", quiet=True,
            )
        else:
            self._button(self.tr("All data"), self.show_data, glyph="ph.arrow-left", quiet=True)
        try:
            dataset = self._data.get(dataset_id) or self._datasets.registered_dataset_summary(dataset_id)
        except XenixError:
            self._note(self.tr("This data is unavailable."))
            return
        source = self._datasets.resolve_dataset_source_presentation(dataset_id)
        self._heading(source.file_name if source is not None else dataset.name)
        siblings = [
            item for item in self._data.values() if dataset.workbook_id is not None
            and item.workbook_id == dataset.workbook_id
        ]
        if len(siblings) > 1:
            sheets = QTabBar()
            sheets.setUsesScrollButtons(True)
            for index, sheet in enumerate(siblings):
                sheets.addTab(sheet.sheet_name or sheet.name)
                if sheet.id == dataset_id:
                    sheets.setCurrentIndex(index)
            sheets.currentChanged.connect(
                lambda index: self.open_dataset(siblings[index].id, from_result=self._source_from_result)
            )
            self._body.insertWidget(self._body.count() - 1, sheets)
        elif dataset.sheet_name:
            self._note(dataset.sheet_name)
        try:
            frame = self._datasets.preview_dataset(dataset.id)
        except (OSError, XenixError, pl.exceptions.PolarsError):
            self._note(self.tr("This data is unavailable."))
        else:
            table = self._preview_table(frame, self._scroll.viewport().width() - 30)
            self._body.insertWidget(self._body.count() - 1, table)
            self._note(self.tr("Preview of up to 25 rows"))
            if dataset_id in self._data:
                self._button(
                    self.tr("Use for this analysis"), lambda: self._use_dataset(dataset),
                    glyph="ph.plus", key="workbench.inspector.use-data",
                )
        if source is not None and source.is_openable and source.open_path is not None:
            original = source.open_path
            self._button(
                self.tr("Open source file"), lambda: self.source_file_requested.emit(original),
                glyph="ph.arrow-square-out", quiet=True,
            )

    def _use_dataset(self, dataset: RegisteredDatasetSummary) -> None:
        try:
            rows, columns = self._datasets.registered_dataset_shape(dataset.id)
        except (OSError, XenixError, pl.exceptions.PolarsError) as exc:
            if not isinstance(exc, XenixError):
                report_exception(exc)
            self.refresh(force=True)
            return
        self.dataset_selected.emit(DatasetAttachmentInput(
            dataset_id=dataset.id, name=dataset.name, row_count=rows, column_count=columns,
        ))

    @staticmethod
    def _preview_table(frame: pl.DataFrame, available_width: int) -> QTableWidget:
        table = QTableWidget(frame.height, frame.width)
        table.setHorizontalHeaderLabels(frame.columns)
        table.verticalHeader().hide()
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        extra = 16 if frame.width * 92 + 2 > available_width else 0
        table.setFixedHeight(min(218, 31 + frame.height * 26 + extra))
        table.verticalHeader().setDefaultSectionSize(26)
        table.horizontalHeader().setMinimumSectionSize(56)
        table.setShowGrid(False)
        style_table(table, transient_scrollbar=True)
        for row, values in enumerate(frame.iter_rows()):
            for col, value in enumerate(values):
                item = QTableWidgetItem("" if value is None else str(value))
                if isinstance(value, (int, float)):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                table.setItem(row, col, item)
        table.horizontalHeader().setDefaultSectionSize(92)
        table.horizontalHeader().setStretchLastSection(True)
        return table
