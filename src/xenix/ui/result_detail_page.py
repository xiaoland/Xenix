"""Display one audit result and emit navigation requests from its evidence."""

from __future__ import annotations

import html
import math
from collections.abc import Callable

from PySide6.QtCore import QCoreApplication, QSignalBlocker, Qt, QUrl, Signal
from PySide6.QtGui import QResizeEvent, QTextDocument
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..services.artifact_service import ResolvedArtifact, build_artifact_uri
from ..services.audit_contracts import (
    AuditDetail, AuditFile, AuditReference,
)
from .picker import Picker
from .design import (
    COLORS,
    GEOMETRY,
    StatusTone,
    apply_theme,
    inspector_page_layout,
    style_button,
    style_scrollbar,
    style_status,
    style_text,
)
from .icons import chevron_icon, icon
from .result_detail_text import result_evidence, result_explanation, result_record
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
        # QLabel's rich-text height-for-width over-reserves block margins; lay the text out once instead.
        if not self.text():
            self.setFixedHeight(0)
            return
        document = QTextDocument()
        document.setDocumentMargin(0)
        document.setDefaultFont(self.font())
        document.setHtml(self.text())
        document.setTextWidth(max(1, self.contentsRect().width()))
        self.setFixedHeight(math.ceil(document.size().height()) + 2)


class ResultDetailPage(QScrollArea):
    task_requested = Signal(int, int)
    thread_requested = Signal(int)
    artifact_requested = Signal(str)
    dataset_requested = Signal(int)
    reference_requested = Signal(object)

    def __init__(
        self, preview: Callable[[AuditReference, int | None, int], QWidget | None], *,
        thread_id: int | None, parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self._build_preview = preview
        self.detail: AuditDetail | None = None
        self.reference: AuditReference | None = None
        self.thread_id = thread_id
        self._display_files: list[AuditFile] = []
        self._title = QLabel(self)
        self._title.setTextFormat(Qt.TextFormat.PlainText)
        self._title.setWordWrap(True)
        style_text(self._title, "heading")
        self._status = QLabel(self)
        self._status.setTextFormat(Qt.TextFormat.PlainText)
        self._status.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        style_text(self._status, "caption")
        self._context = QLabel(self)
        self._context.setTextFormat(Qt.TextFormat.RichText)
        self._context.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self._context.setWordWrap(True)
        style_text(self._context, "caption")
        self._context.linkActivated.connect(self._open_thread)
        self._state = QLabel(self)
        self._state.setWordWrap(True)
        style_text(self._state, "caption")
        style_status(self._state, "neutral")
        self._explanation = identify(self._detail_text(), "results.explanation")
        self._evidence_toggle = identify(QPushButton(self), "results.evidence.toggle")
        self._evidence_toggle.setCheckable(True)
        self._evidence_toggle.toggled.connect(self._toggle_evidence)
        self._evidence = identify(self._detail_text(), "results.evidence")
        self._record = self._detail_text()
        self._record.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._files = Picker(self)
        self._open = identify(QPushButton(self), "workbench.inspector.open-original")
        self._open.setIcon(icon("ph.arrow-square-out"))
        self._open.clicked.connect(self._open_file)
        self._files.currentIndexChanged.connect(self._file_changed)
        self._job = QPushButton(self)
        self._job.clicked.connect(self._open_task)
        self._data = QPushButton(self)
        self._data.clicked.connect(self._open_data)
        self._raw = QPushButton(self)
        self._raw.setCheckable(True)
        self._raw.toggled.connect(self._toggle_raw)
        for combo in (self._files,):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        # Opening the file is one route among several, not the page's commit action.
        style_button(self._open, "secondary")
        for button in (self._evidence_toggle, self._raw, self._job, self._data):
            style_button(button, "quiet", compact=True, align_left=True)
            button.setMinimumHeight(GEOMETRY.control_height - 4)
        self._job.setIcon(icon("ph.list-bullets"))
        self._data.setIcon(icon("ph.table"))
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        style_scrollbar(self.verticalScrollBar(), transient=True)
        detail_body = QWidget()
        apply_theme(detail_body, background=COLORS.subtle)
        detail = inspector_page_layout(detail_body)
        self.setWidget(detail_body)
        heading = QVBoxLayout()
        heading.setSpacing(GEOMETRY.micro_gap)
        heading.addWidget(self._title)
        meta = QHBoxLayout()
        meta.setSpacing(GEOMETRY.control_gap)
        meta.addWidget(self._status)
        meta.addWidget(self._context)
        meta.addStretch(1)
        heading.addLayout(meta)
        detail.addLayout(heading)
        self._preview_layout = QVBoxLayout()
        self._preview: QWidget | None = None
        self._preview_key: tuple[AuditReference, int | None] | None = None
        detail.addLayout(self._preview_layout)
        files = QHBoxLayout()
        files.addWidget(self._files, 1)
        files.addWidget(self._open, 0, Qt.AlignmentFlag.AlignLeft)
        files.addStretch()
        detail.addLayout(files)
        detail.addWidget(self._state)
        detail.addWidget(self._explanation)
        self._divider = QFrame(self)
        self._divider.setFixedHeight(1)
        self._divider.setStyleSheet(f"background: {COLORS.line}; border: 0;")
        detail.addSpacing(GEOMETRY.micro_gap)
        detail.addWidget(self._divider)
        links = QVBoxLayout()
        links.setSpacing(0)
        for widget in (self._evidence_toggle, self._evidence, self._raw, self._record, self._data, self._job):
            links.addWidget(widget)
        detail.addLayout(links)
        detail.addStretch()
    def show_state(self, text: str) -> None:
        self._state.setText(text)
        self._state.show()

    def show_artifact_metadata(self, artifact: ResolvedArtifact) -> None:
        self._title.setText(artifact.title)
        self._set_files([AuditFile(
            artifact_id=artifact.artifact_id, title=artifact.title,
            available=artifact.exists and artifact.ready_to_open,
        )])

    def show_detail(self, detail: AuditDetail) -> None:
        if self.detail != detail:
            self.detail = detail
            self._render_detail()
        else:
            self._render_state(detail)

    def position(self) -> tuple[bool, bool, int]:
        return self._evidence_toggle.isChecked(), self._raw.isChecked(), self.verticalScrollBar().value()

    def restore_expansion(self, evidence: bool, raw: bool) -> None:
        self._evidence_toggle.setChecked(evidence)
        self._raw.setChecked(raw)

    def retranslate_ui(self) -> None:
        for button, label in (
            (self._evidence_toggle, QCoreApplication.translate("ResultsView", "Sources and evidence")),
            (self._raw, QCoreApplication.translate("ResultsView", "Original records and history")),
            (self._data, QCoreApplication.translate("ResultsView", "View in Data")),
            (self._job, QCoreApplication.translate("ResultsView", "View background task")),
        ):
            button.setText(label)
        self._sync_actions()
        self._render_detail()

    def clear(self) -> None:
        self.detail = None
        self._title.clear()
        self._status.clear()
        self._status.hide()
        self._state.clear()
        self._state.hide()
        self._explanation.setText("")
        self._explanation.hide()
        self._set_files([])
        self._evidence_toggle.setChecked(False)
        self._raw.setChecked(False)
        self._evidence.setText("")
        self._record.setText("")
        self.verticalScrollBar().setValue(0)
        self._sync_actions()
        self._toggle_evidence(False)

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

    def _render_state(self, detail: AuditDetail) -> None:
        summary = detail.summary
        if summary.status in {"pending", "running"}:
            state = QCoreApplication.translate("ResultsView", "Waiting for task results; no interpretation yet.")
        elif detail.explanations:
            state = ""
        elif summary.rationale:
            state = QCoreApplication.translate("ResultsView", "Output available; the Agent has not interpreted it yet.")
        else:
            state = QCoreApplication.translate("ResultsView", "No Agent explanation was saved for this output.")
        statuses = {
            "pending": QCoreApplication.translate("ResultsView", "Queued"),
            "running": QCoreApplication.translate("ResultsView", "Running"),
            "succeeded": QCoreApplication.translate("ResultsView", "Succeeded"),
            "failed": QCoreApplication.translate("ResultsView", "Failed"),
            "cancelled": QCoreApplication.translate("ResultsView", "Cancelled"),
        }
        tones: dict[str, StatusTone] = {
            "pending": "neutral", "running": "info", "succeeded": "success", "failed": "error", "cancelled": "neutral",
        }
        self._status.setText(statuses.get(summary.status, summary.status) if summary.status else "")
        style_status(self._status, tones.get(summary.status or "", "neutral"))
        self._status.setVisible(bool(self._status.text()))
        self._state.setText(state)
        self._state.setVisible(bool(state))

    def _render_detail(self) -> None:
        detail = self.detail
        if detail is None:
            return
        summary = detail.summary
        self._title.setText(summary.title)
        self._render_state(detail)
        self._set_files(detail.files)
        explanation = result_explanation(detail)
        self._explanation.setText(explanation)
        self._explanation.setVisible(bool(explanation))
        self._evidence.setText(result_evidence(detail))
        self._sync_actions()
        self._toggle_evidence(self._evidence_toggle.isChecked())

    def _toggle_evidence(self, expanded: bool) -> None:
        self._evidence_toggle.setIcon(chevron_icon(expanded=expanded))
        self._evidence.setVisible(expanded)
        detail = self.detail
        has_record = bool(detail is not None and (detail.evidence or len(detail.explanations) > 1))
        self._raw.setVisible(expanded and has_record)
        self._toggle_raw(expanded and self._raw.isChecked() and has_record)

    def _toggle_raw(self, expanded: bool) -> None:
        self._raw.setIcon(chevron_icon(expanded=self._raw.isChecked()))
        self._record.setVisible(expanded)
        detail = self.detail
        if expanded and detail is not None:
            self._record.setText(result_record(detail))

    def _set_files(self, files: list[AuditFile]) -> None:
        selected_file = self._files.currentData()
        if selected_file is None and self.reference is not None and self.reference.kind == "artifact":
            selected_file = self.reference.id
        self._display_files = files
        with QSignalBlocker(self._files):
            self._files.clear()
            for file in files:
                title = file.title if file.available else f"{file.title} ({QCoreApplication.translate("ResultsView", 'File unavailable')})"
                self._files.addItem(title, file.artifact_id)
            self._files.setCurrentIndex(max(0, self._files.findData(selected_file)))
        self._file_changed()

    def _file_changed(self, *_args: object) -> None:
        self._sync_actions()
        reference = self.reference
        file_id = self._files.currentData() if self._open.isEnabled() else None
        key = (reference, file_id) if reference is not None and (self.detail is not None or file_id) else None
        if key != self._preview_key:
            self._preview_key = key
            if self._preview is not None:
                self._preview_layout.removeWidget(self._preview)
                self._preview.hide()
                self._preview.deleteLater()
            self._preview = self._build_preview(*key, self.viewport().width()) if key else None
            if self._preview is not None:
                self._preview_layout.addWidget(self._preview)

    def _activate(self, url: QUrl) -> None:
        parts = url.toString().split(":")
        if len(parts) == 3 and parts[0] == "audit":
            self.reference_requested.emit(AuditReference.model_validate({"kind": parts[1], "id": parts[2]}))

    def _sync_actions(self) -> None:
        detail = self.detail
        files = self._display_files
        selected_file = next((file for file in files if file.artifact_id == self._files.currentData()), None)
        self._files.setVisible(len(files) > 1)
        self._open.setVisible(bool(files))
        self._open.setEnabled(selected_file is not None and selected_file.available)
        self._open.setText(
            QCoreApplication.translate("ResultsView", "File unavailable") if selected_file is not None and not selected_file.available
            else QCoreApplication.translate("ResultsView", "Open original")
        )
        self._open.setToolTip(selected_file.title if selected_file is not None else "")
        self._job.setVisible(bool(detail and detail.summary.task_id and detail.summary.thread_available))
        self._data.setVisible(detail is not None and detail.summary.reference.kind == "dataset")
        self._evidence_toggle.setVisible(detail is not None)
        self._divider.setVisible(detail is not None)
        summary = detail.summary if detail is not None else None
        source = ""
        if summary is not None and summary.thread_id is not None and summary.thread_id != self.thread_id:
            if summary.thread_available:
                title = html.escape(summary.thread_title or f"#{summary.thread_id}")
                source = f'<a href="origin" style="color:{COLORS.link}">{title}</a>'
            else:
                source = html.escape(QCoreApplication.translate("ResultsView", "Source conversation unavailable"))
        self._context.setText(source)
        self._context.setVisible(bool(source))

    def _open_file(self) -> None:
        if self._open.isEnabled():
            self.artifact_requested.emit(build_artifact_uri(self._files.currentData()))

    def _open_data(self) -> None:
        if self.detail is not None:
            self.dataset_requested.emit(self.detail.summary.reference.id)

    def _open_task(self) -> None:
        if self.detail:
            summary = self.detail.summary
            if summary.task_id is not None and summary.thread_id is not None and summary.thread_available:
                self.task_requested.emit(summary.task_id, summary.thread_id)

    def _open_thread(self, _link: str) -> None:
        if self.detail is not None:
            summary = self.detail.summary
            if summary.thread_id is not None and summary.thread_available and summary.thread_id != self.thread_id:
                self.thread_requested.emit(summary.thread_id)
