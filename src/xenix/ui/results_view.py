"""Browse results, preview files, and follow recorded evidence in the workbench."""

from __future__ import annotations

import html
import json
from collections.abc import Callable

from PySide6.QtCore import QEvent, QSignalBlocker, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..exceptions import NotFoundError, report_exception
from ..services.artifact_service import ResolvedArtifact, build_artifact_uri
from ..services.audit_contracts import AuditDetail, AuditFile, AuditMembership, AuditReference, AuditScope, AuditSummary
from ..services.audit_service import AuditQueryService
from .async_read import AsyncRead
from .motion import CatalogRows, PageStack, reveal
from .picker import Picker
from .design import (
    COLORS,
    GEOMETRY,
    apply_theme,
    inspector_page_layout,
    style_button,
    style_input,
    style_scrollbar,
    style_table,
    style_text,
)
from .icons import chevron_icon, icon
from .semantic_identity import identify


class _ResultText(QLabel):
    def setText(self, text: str) -> None:
        super().setText(text)
        self._fit_height()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._fit_height()

    def _fit_height(self) -> None:
        self.setMinimumHeight(max(0, self.heightForWidth(self.width())) if self.text() else 0)


class ResultsView(QWidget):
    task_requested = Signal(int, int)
    thread_requested = Signal(int)
    artifact_requested = Signal(str)
    dataset_requested = Signal(int)

    def __init__(
        self, *, service: AuditQueryService,
        preview: Callable[[AuditReference, int | None, int], QWidget | None],
        thread_id: int | None = None, parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        apply_theme(self, background=COLORS.subtle)
        identify(self, "workbench.results")
        self._service = service
        self._build_preview = preview
        self._thread_id = thread_id
        self._project_id: int | None = None
        self._task_id: int | None = None
        self._open_single = False
        self._limit = 50
        self._items: list[AuditSummary] = []
        self._detail: AuditDetail | None = None
        self._reference: AuditReference | None = None
        self._linked_artifact: ResolvedArtifact | None = None
        self._display_files: list[AuditFile] = []
        self._history: list[tuple[AuditReference, bool, bool, int]] = []
        self._restore_position: tuple[bool, bool, int] | None = None
        self._closed = False
        self._list_loading = False
        self._detail_loading = False
        self._list_read = AsyncRead(self)
        self._detail_read = AsyncRead(self)
        self._list_read.loaded.connect(self._on_list)
        self._detail_read.loaded.connect(self._on_detail)
        self._category = Picker(self)
        self._membership = identify(Picker(self), "results.membership")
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
        style_table(self._list, transient_scrollbar=True)
        self._rows = CatalogRows(self._list, self._catalog_state)
        self._list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._list.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._list.setSelectionMode(QAbstractItemView.SingleSelection)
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
        self._back = identify(QPushButton(self), "results.back")
        self._back.setIcon(icon("ph.arrow-left"))
        self._back.clicked.connect(self._go_back)
        self._title = QLabel(self)
        self._title.setTextFormat(Qt.TextFormat.PlainText)
        self._title.setWordWrap(True)
        style_text(self._title, "heading")
        self._context = QLabel(self)
        self._context.setTextFormat(Qt.TextFormat.RichText)
        self._context.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self._context.setWordWrap(True)
        style_text(self._context, "caption")
        self._context.linkActivated.connect(self._open_thread)
        self._state = QLabel(self)
        self._state.setWordWrap(True)
        style_text(self._state, "caption")
        self._explanation = identify(self._detail_text(), "results.explanation")
        self._evidence_toggle = identify(QPushButton(self), "results.evidence.toggle")
        self._evidence_toggle.setCheckable(True)
        self._evidence_toggle.toggled.connect(self._toggle_evidence)
        self._evidence = identify(self._detail_text(), "results.evidence")
        self._record = self._detail_text()
        self._record.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._files = Picker(self)
        self._open = identify(QPushButton(self), "workbench.inspector.open-original")
        self._open.setIcon(icon("ph.arrow-square-out", color=COLORS.on_action))
        self._open.clicked.connect(self._open_file)
        self._files.currentIndexChanged.connect(self._file_changed)
        self._job = QPushButton(self)
        self._job.clicked.connect(self._open_task)
        self._data = QPushButton(self)
        self._data.clicked.connect(self._open_data)
        self._raw = QPushButton(self)
        self._raw.setCheckable(True)
        self._raw.toggled.connect(self._toggle_raw)
        for combo in (self._membership, self._category, self._files):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        style_button(self._open, "primary")
        for button in (self._refresh, self._more, self._back, self._clear_task):
            style_button(button, "quiet")
        for button in (self._evidence_toggle, self._raw, self._job, self._data):
            style_button(button, "quiet", align_left=True)
        self._job.setIcon(icon("ph.list-bullets"))
        self._data.setIcon(icon("ph.table"))
        self._detail_page = QScrollArea(self)
        self._detail_page.setFrameShape(QFrame.Shape.NoFrame)
        self._detail_page.setWidgetResizable(True)
        self._detail_page.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        style_scrollbar(self._detail_page.verticalScrollBar(), transient=True)
        detail_body = QWidget()
        apply_theme(detail_body, background=COLORS.subtle)
        detail = inspector_page_layout(detail_body)
        self._detail_page.setWidget(detail_body)
        detail.addWidget(self._title)
        detail.addWidget(self._context)
        detail.addWidget(self._state)
        files = QHBoxLayout()
        files.addWidget(self._files, 1)
        files.addWidget(self._open, 0, Qt.AlignmentFlag.AlignLeft)
        detail.addLayout(files)
        self._preview_layout = QVBoxLayout()
        self._preview: QWidget | None = None
        self._preview_key: tuple[AuditReference, int | None] | None = None
        detail.addLayout(self._preview_layout)
        detail.addWidget(self._explanation)
        detail.addWidget(self._evidence_toggle)
        detail.addWidget(self._evidence)
        detail.addWidget(self._raw)
        detail.addWidget(self._record)
        detail.addWidget(self._data)
        detail.addWidget(self._job)
        detail.addStretch()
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
        self._clear_detail()
        self._list.hide()

    def set_scope(self, thread_id: int | None, project_id: int | None) -> None:
        if (self._thread_id, self._project_id) == (thread_id, project_id):
            return
        self._thread_id = thread_id
        self._project_id = project_id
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
            self._reference = None
            self._detail_loading = False
            self._clear_detail()
            self._state.setText(self.tr("This result is unavailable."))
            self._state.show()
            self._view.setCurrentWidget(self._detail_page)
            return
        self._open_reference(AuditReference(kind="artifact", id=artifact.artifact_id))

    def focus_reference(self, reference: AuditReference) -> None:
        if self._view.currentWidget() is self._detail_page and self._reference and self._reference != reference:
            self._history.append(
                (
                    self._reference,
                    self._evidence_toggle.isChecked(),
                    self._raw.isChecked(),
                    self._detail_page.verticalScrollBar().value(),
                )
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
        has_scope = self._thread_id is not None or self._project_id is not None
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
        self._reference = None
        self._list_loading = False
        self._list_read.invalidate()
        self._more.hide()
        self._rows.begin_filter(reset=reset)
        if reset:
            self._items = []
            self._list.hide()
        self._clear_detail()
        self._sync_catalog_controls()
        self.refresh()

    def refresh(self) -> None:
        if self._closed or not self.isVisible():
            return
        if self._view.currentWidget() is self._detail_page:
            if self._reference is not None:
                self._load_detail(self._reference)
            return
        if self._list_loading:
            return
        category, search, limit = self._category.currentData() or "", self._search.text(), self._limit + 1
        if self._thread_id is not None:
            scope, task_id = AuditScope(thread_id=self._thread_id), self._task_id
            membership: AuditMembership | None = self._membership.currentData() if task_id is None else None
            self._list_read.submit(lambda: self._service.list_outputs(
                scope, category=category, search=search, limit=limit, task_id=task_id, membership=membership,
            ))
        elif self._project_id is not None:
            project_id = self._project_id
            self._list_read.submit(lambda: self._service.list_project_outputs(
                project_id, category=category, search=search, limit=limit,
            ))
        else:
            self._catalog_state.setText(self.tr("Open a conversation to see its results."))
            return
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
        active = self._list.currentItem()
        selected_reference = self._reference if self._view.currentWidget() is self._detail_page else (
            active.data(Qt.ItemDataRole.UserRole) if active is not None else self._reference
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

    def _select(self, item: QTableWidgetItem) -> None:
        self.focus_reference(self._items[item.row()].reference)

    def _clear_detail(self) -> None:
        self._detail = None
        self._title.clear()
        self._state.clear()
        self._state.hide()
        self._explanation.setText("")
        self._explanation.hide()
        self._set_files([])
        self._evidence_toggle.setChecked(False)
        self._raw.setChecked(False)
        self._evidence.setText("")
        self._record.setText("")
        self._detail_page.verticalScrollBar().setValue(0)
        self._sync_actions()
        self._toggle_evidence(False)

    def _load_detail(self, reference: AuditReference) -> None:
        if self._detail_loading and reference == self._reference:
            return
        if self._reference != reference:
            self._reference = reference
            self._clear_detail()
            self._state.setText(self.tr("Loading recorded evidence…"))
            self._state.show()
        thread_id = self._thread_id
        self._detail_loading = True
        self._detail_read.submit(lambda: self._service.get_detail(reference, thread_id=thread_id))

    def _on_detail(self, result: AuditDetail | Exception) -> None:
        self._detail_loading = False
        if isinstance(result, Exception):
            self._state.setText(self.tr("Evidence could not be loaded. Retry with Refresh."))
            self._state.show()
            self._timer.stop()
            artifact = self._linked_artifact
            if artifact is not None and self._reference == AuditReference(kind="artifact", id=artifact.artifact_id):
                self._title.setText(artifact.title)
                self._set_files([AuditFile(
                    artifact_id=artifact.artifact_id, title=artifact.title,
                    available=artifact.exists and artifact.ready_to_open,
                )])
                if isinstance(result, NotFoundError):
                    self._state.setText(self.tr("No recorded evidence is available for this result."))
                    return
            report_exception(result)
            return
        if self.isVisible() and not self._timer.isActive():
            self._timer.start()
        if self._detail != result:
            self._detail = result
            self._render_detail()
        else:
            self._render_state(result)
        if self._restore_position is not None:
            evidence, raw, position = self._restore_position
            self._restore_position = None
            self._evidence_toggle.setChecked(evidence)
            self._raw.setChecked(raw)
            reference = self._reference

            def restore_scroll() -> None:
                if not self._closed and self._reference == reference:
                    self._detail_page.verticalScrollBar().setValue(position)

            QTimer.singleShot(0, self, restore_scroll)

    def _detail_text(self) -> QLabel:
        label = _ResultText(self)
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        label.setOpenExternalLinks(False)
        label.setWordWrap(True)
        label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        policy = label.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        label.setSizePolicy(policy)
        label.linkActivated.connect(lambda url: self._activate(QUrl(url)))
        return label

    @staticmethod
    def _text(value: object) -> str:
        return html.escape(str(value)).replace("\n", "<br>")

    def _record_fields(self, values: dict, *, indent: int = 0) -> str:
        names = {
            "evaluation": self.tr("Evaluation"),
            "baseline_evaluation": self.tr("Baseline evaluation"),
            "split_facts": self.tr("Data split"),
            "test_rows": self.tr("Test rows"),
            "train_rows": self.tr("Training rows"),
            "row_count": self.tr("Total rows"),
            "rendered_row_count": self.tr("Rendered rows"),
            "truncated": self.tr("Partial data"),
            "warnings": self.tr("Limitations"),
            "error": self.tr("Error"),
            "source_file": self.tr("Source file"),
            "sheet": self.tr("Worksheet"),
            "operation": self.tr("Operation"),
        }
        rows = []
        margin = min(indent, 3) * GEOMETRY.control_gap
        for key, value in values.items():
            label = self._text(names.get(key, key.replace('_', ' ')))
            heading = f"<b>{label}</b>"
            if isinstance(value, dict):
                rows.append(f"<p style='margin-left:{margin}px; margin-bottom:3px'>{heading}</p>")
                rows.append(self._record_fields(value, indent=indent + 1))
                continue
            elif isinstance(value, list):
                rendered = "<br>".join(self._text(item) for item in value)
            elif isinstance(value, bool):
                rendered = self.tr("Yes") if value else self.tr("No")
            elif value is None:
                rendered = self.tr("None")
            else:
                rendered = self._text(value)
            rows.append(
                f"<p style='margin-left:{margin}px; margin-bottom:8px'>{heading}<br>{rendered}</p>"
            )
        return "".join(rows)

    def _render_state(self, detail: AuditDetail) -> None:
        summary = detail.summary
        if summary.status in {"pending", "running"}:
            state = self.tr("Waiting for task results; no interpretation yet.")
        elif detail.explanations:
            state = ""
        elif summary.rationale:
            state = self.tr("Output available; the Agent has not interpreted it yet.")
        else:
            state = self.tr("No Agent explanation was saved for this output.")
        statuses = {
            "pending": self.tr("Queued"),
            "running": self.tr("Running"),
            "succeeded": self.tr("Succeeded"),
            "failed": self.tr("Failed"),
            "cancelled": self.tr("Cancelled"),
        }
        status = self.tr("Task: {status}").format(status=statuses.get(summary.status, summary.status)) if summary.status else ""
        self._state.setText("  ".join(filter(None, (status, state))))
        self._state.setVisible(bool(self._state.text()))

    def _render_detail(self) -> None:
        detail = self._detail
        if detail is None:
            return
        summary = detail.summary
        self._title.setText(summary.title)
        self._render_state(detail)
        self._set_files(detail.files)
        body = ""
        if detail.explanations:
            interpretation = detail.explanations[0]
            label = self.tr("Agent interpretation")
            body += self._section(self.tr("What the result means"), f"<p>{self._text(interpretation.text)}</p>")
            body += f"<p><small>{label}&emsp;{interpretation.created_at.astimezone():%Y-%m-%d %H:%M}</small></p>"
        if summary.rationale:
            body += self._section(self.tr("Why this approach"), f"<p>{self._text(summary.rationale)}</p>")
        evidence = detail.evidence
        graph = evidence.get("analysis_graph", {})
        if graph.get("truncated") or graph.get("warnings"):
            body += self._section(self.tr("Limitations"), self._record_fields(
                {
                    key: graph[key]
                    for key in ("row_count", "rendered_row_count", "truncated", "warnings")
                    if key in graph
                }
            ))
        evaluation = evidence.get("evaluation", evidence)
        facts = {
            key: evaluation[key]
            for key in ("evaluation", "baseline_evaluation", "comparison", "split_facts", "error")
            if key in evaluation
        }
        self._explanation.setText(body)
        self._explanation.setVisible(bool(body))
        inputs = ""
        roles = {
            "training input": self.tr("Training input"),
            "apply input": self.tr("Application input"),
            "model": self.tr("Model"),
            "evaluation": self.tr("Evaluation"),
            "recorded parent": self.tr("Upstream dataset"),
            "input": self.tr("Input"),
        }
        for item in detail.inputs:
            role = self._text(roles.get(item.role, item.role)) + "&emsp;" if item.role else ""
            inputs += f"<p>{role}{self._evidence_link(item.reference, item.title)}</p>"
        if not detail.inputs:
            inputs += "<p>" + self.tr("No upstream inputs recorded.") + "</p>"
        source = {key: value for key, value in evidence.items() if key in {"source_file", "sheet", "operation"}}
        if source:
            inputs += self._record_fields(source)
        inputs = self._section(self.tr("Inputs and source"), inputs)
        if detail.explanations:
            titles = {item.reference: item.title for item in detail.inputs}
            citations = [ref for ref in detail.explanations[0].evidence if ref not in titles]
            if citations:
                inputs += self._section(
                    self.tr("Evidence cited in the interpretation"),
                    "".join(f"<p>{self._evidence_link(ref, ref.key)}</p>" for ref in citations),
                )
        if facts:
            inputs += self._section(self.tr("Recorded evidence"), self._record_fields(facts))
        for title, values in (
            (self.tr("Submitted parameters"), detail.submitted_parameters),
            (self.tr("Effective parameters"), detail.effective_parameters),
            (self.tr("Selected tuning parameters"), detail.selected_parameters),
        ):
            if values is not None:
                inputs += self._section(
                    title, self._record_fields(values) if values else "<p>" + self.tr("None") + "</p>",
                )
        self._evidence.setText(inputs)
        self._sync_actions()
        self._toggle_evidence(self._evidence_toggle.isChecked())

    def _evidence_link(self, reference: AuditReference, title: str) -> str:
        return f"<a style='color:{COLORS.link}' href='audit:{reference.kind}:{reference.id}'>{self._text(title)}</a>"

    @staticmethod
    def _section(title: str, content: str) -> str:
        return f"<h3 style='font-size:11pt; margin-top:8px; margin-bottom:4px'>{title}</h3>{content}"

    def _toggle_evidence(self, expanded: bool) -> None:
        self._evidence_toggle.setIcon(chevron_icon(expanded=expanded))
        self._evidence.setVisible(expanded)
        detail = self._detail
        has_record = bool(detail is not None and (detail.evidence or len(detail.explanations) > 1))
        self._raw.setVisible(expanded and has_record)
        self._toggle_raw(expanded and self._raw.isChecked() and has_record)

    def _toggle_raw(self, expanded: bool) -> None:
        self._raw.setIcon(chevron_icon(expanded=self._raw.isChecked()))
        self._record.setVisible(expanded)
        detail = self._detail
        if expanded and detail is not None:
            body = ""
            if len(detail.explanations) > 1:
                history = ""
                for old in detail.explanations[1:]:
                    history += f"<p>{old.created_at.astimezone():%Y-%m-%d %H:%M}&emsp;{old.thread_id}<br>{self._text(old.text)}</p>"
                body += self._section(self.tr("Earlier and other-conversation interpretations"), history)
            if detail.evidence:
                payload = self._text(json.dumps(detail.evidence, ensure_ascii=False, indent=2, default=str))
                body += f"<p style='font-family: monospace; white-space: pre-wrap'>{payload}</p>"
            self._record.setText(body)

    def _set_files(self, files: list[AuditFile]) -> None:
        selected_file = self._files.currentData()
        if selected_file is None and self._reference is not None and self._reference.kind == "artifact":
            selected_file = self._reference.id
        self._display_files = files
        with QSignalBlocker(self._files):
            self._files.clear()
            for file in files:
                title = file.title if file.available else f"{file.title} ({self.tr('File unavailable')})"
                self._files.addItem(title, file.artifact_id)
            self._files.setCurrentIndex(max(0, self._files.findData(selected_file)))
        self._file_changed()

    def _file_changed(self, *_args: object) -> None:
        self._sync_actions()
        reference = self._reference
        file_id = self._files.currentData() if self._open.isEnabled() else None
        key = (reference, file_id) if reference is not None and (self._detail is not None or file_id) else None
        if key != self._preview_key:
            self._preview_key = key
            if self._preview is not None:
                self._preview_layout.removeWidget(self._preview)
                self._preview.hide()
                self._preview.deleteLater()
            self._preview = self._build_preview(*key, self._detail_page.viewport().width()) if key else None
            if self._preview is not None:
                self._preview_layout.addWidget(self._preview)

    def _activate(self, url: QUrl) -> None:
        parts = url.toString().split(":")
        if len(parts) == 3 and parts[0] == "audit":
            self.focus_reference(AuditReference(kind=parts[1], id=int(parts[2])))

    def _go_back(self) -> None:
        if self._history:
            reference, evidence, raw, position = self._history.pop()
            self._restore_position = (evidence, raw, position)
            self._open_reference(reference)
        else:
            self._show_catalog()

    def _sync_actions(self, *_args) -> None:
        detail = self._detail
        files = self._display_files
        selected_file = next((file for file in files if file.artifact_id == self._files.currentData()), None)
        self._files.setVisible(len(files) > 1)
        self._open.setVisible(bool(files))
        self._open.setEnabled(selected_file is not None and selected_file.available)
        self._open.setText(
            self.tr("File unavailable") if selected_file is not None and not selected_file.available
            else self.tr("Open original")
        )
        self._open.setToolTip(selected_file.title if selected_file is not None else "")
        self._job.setVisible(bool(detail and detail.summary.task_id and detail.summary.thread_available))
        self._data.setVisible(detail is not None and detail.summary.reference.kind == "dataset")
        self._evidence_toggle.setVisible(detail is not None)
        summary = detail.summary if detail is not None else None
        source = ""
        if summary is not None and summary.thread_id is not None and summary.thread_id != self._thread_id:
            if summary.thread_available:
                title = html.escape(summary.thread_title or f"#{summary.thread_id}")
                source = f'<a href="origin" style="color:{COLORS.link}">{title}</a>'
            else:
                source = html.escape(self.tr("Source conversation unavailable"))
        self._context.setText(source)
        self._context.setVisible(bool(source))

    def _open_file(self, *_args) -> None:
        if self._open.isEnabled():
            self.artifact_requested.emit(build_artifact_uri(self._files.currentData()))

    def _open_data(self) -> None:
        if self._detail is not None:
            self.dataset_requested.emit(self._detail.summary.reference.id)

    def _open_task(self) -> None:
        if self._detail:
            summary = self._detail.summary
            if summary.task_id is not None and summary.thread_id is not None and summary.thread_available:
                self.task_requested.emit(summary.task_id, summary.thread_id)

    def _open_thread(self, _link: str) -> None:
        if self._detail is not None:
            summary = self._detail.summary
            if summary.thread_id is not None and summary.thread_available and summary.thread_id != self._thread_id:
                self.thread_requested.emit(summary.thread_id)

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
            (self._evidence_toggle, self.tr("Sources and evidence")),
            (self._raw, self.tr("Original records and history")),
            (self._data, self.tr("View in Data")),
            (self._job, self.tr("View background task")),
        ):
            button.setText(label)
        self._sync_view(self._view.currentIndex())
        self._sync_actions()
        self._render_detail()

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()

    def hideEvent(self, event) -> None:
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
