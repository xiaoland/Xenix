"""Main Knowledge Workspace dialog: document library, status, and import entry."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QPoint, Qt, QThreadPool, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from ...exceptions import report_exception
from ...services.knowledge_formats import (
    SUPPORTED_KNOWLEDGE_SUFFIXES,
    knowledge_file_dialog_filter,
)
from ..design import apply_theme, style_button, style_text
from ..dialogs import show_message
from ._tasks import (
    WORKSPACE_ACTIVE_POLL_INTERVAL_MS,
    _DocumentRemovalTask,
    _DocumentsLoadTask,
    _DocumentViewportState,
    _KnowledgeFileDropAdapter,
    _StatusLoadTask,
)
from .document_table import KnowledgeDocumentTable, confirm_document_removal
from .workspace_status import workspace_status_text
from .task_queue_dialog import KnowledgeTaskQueueDialog

if TYPE_CHECKING:
    from ...services.knowledge_document_lifecycle_service import (
        KnowledgeDocumentLifecycleService,
    )
    from ...services.knowledge_service import KnowledgeDocumentSummary
    from ...services.knowledge_task_query import KnowledgeTaskQueryService
    from ...services.knowledge_workspace_service import (
        KnowledgeTaskActions,
        KnowledgeWorkspaceDocuments,
        KnowledgeWorkspaceService,
        KnowledgeWorkspaceStatus,
    )


class KnowledgeWorkspaceDialog(QDialog):
    def __init__(
        self,
        *,
        actions: KnowledgeTaskActions,
        task_query_service: KnowledgeTaskQueryService | None = None,
        workspace_service: KnowledgeWorkspaceService | None = None,
        document_lifecycle_service: KnowledgeDocumentLifecycleService | None = None,
        open_knowledge_settings: Callable[[], None] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        apply_theme(self)
        self.setWindowModality(Qt.NonModal)
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        self._actions = actions
        self._task_query = task_query_service
        self._workspace_service = workspace_service
        self._document_lifecycle = document_lifecycle_service
        self._open_knowledge_settings = open_knowledge_settings
        self._queue_dialog: KnowledgeTaskQueueDialog | None = None
        self._thread_pool = QThreadPool(self)
        self._shutdown = False
        self._lifecycle_generation = 0
        self._request_sequence = 0
        self._documents_request_id: int | None = None
        self._status_request_id: int | None = None
        self._document_tasks: dict[int, _DocumentsLoadTask] = {}
        self._status_tasks: dict[int, _StatusLoadTask] = {}
        self._documents_pending = False
        self._status_pending = False
        self._removal_task: _DocumentRemovalTask | None = None
        self._removing_document_id: int | None = None
        self._active = False
        self._document_state = _DocumentViewportState.COLD
        self._last_documents: KnowledgeWorkspaceDocuments | None = None
        self._last_status: KnowledgeWorkspaceStatus | None = None
        self._status_failed = False
        self._drop_adapter = _KnowledgeFileDropAdapter(self)
        self._drop_adapter.files_dropped.connect(self._submit_import_paths)

        self._documents = KnowledgeDocumentTable(self)
        self._documents.customContextMenuRequested.connect(self._show_document_context_menu)
        self._empty_state = QLabel(self)
        self._empty_state.setAlignment(Qt.AlignCenter)
        style_text(self._empty_state, "body")
        self._footer_status = QLabel(self)
        style_text(self._footer_status, "caption")

        self._import_button = QPushButton(self)
        self._queue_button = QPushButton(self)
        self._settings_button = QPushButton(self)
        self._refresh_button = QPushButton(self)
        style_button(self._import_button, "primary")
        style_button(self._queue_button)
        style_button(self._settings_button, "quiet")
        style_button(self._refresh_button, "quiet")
        self._import_button.clicked.connect(self._choose_files)
        self._queue_button.clicked.connect(self.open_task_queue)
        self._settings_button.clicked.connect(self._open_settings)
        self._refresh_button.clicked.connect(self.refresh_documents)
        self._settings_button.setVisible(self._open_knowledge_settings is not None)
        self._queue_button.setVisible(self._task_query is not None)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(WORKSPACE_ACTIVE_POLL_INTERVAL_MS)
        self._refresh_timer.timeout.connect(self.refresh_documents)

        buttons = QHBoxLayout()
        buttons.addWidget(self._import_button)
        buttons.addWidget(self._queue_button)
        buttons.addStretch(1)
        buttons.addWidget(self._settings_button)
        layout = QVBoxLayout(self)
        layout.addLayout(buttons)
        layout.addWidget(self._documents, 1)
        layout.addWidget(self._empty_state, 1)
        footer = QHBoxLayout()
        self._footer_status.setWordWrap(True)
        footer.addWidget(self._footer_status, 1)
        footer.addWidget(self._refresh_button)
        layout.addLayout(footer)
        for drop_target in (self, self._documents.viewport(), self._empty_state):
            self._drop_adapter.attach(drop_target)
        self.resize(860, 520)
        self.retranslate_ui()

    def open_task_queue(self) -> None:
        if self._task_query is None:
            return
        if self._queue_dialog is None:
            self._queue_dialog = KnowledgeTaskQueueDialog(
                task_query=self._task_query,
                actions=self._actions,
                parent=self,
            )
        self._queue_dialog.show()
        self._queue_dialog.raise_()
        self._queue_dialog.activateWindow()
        self._queue_dialog.refresh()

    def open_import_queue(self) -> None:
        self.open_task_queue()

    def _choose_files(self) -> None:
        paths, _selected = QFileDialog.getOpenFileNames(
            self,
            self.tr("Import Knowledge"),
            "",
            knowledge_file_dialog_filter(self.tr("Knowledge documents")),
        )
        self._submit_import_paths(paths)

    def _submit_import_paths(self, paths: list[str]) -> None:
        accepted = _accepted_import_paths(paths)
        if not accepted:
            return
        queued = False
        failed_count = 0
        for path in accepted:
            try:
                self._actions.enqueue_file(path)
                queued = True
            except Exception as exc:
                report_exception(exc)
                failed_count += 1
        if queued:
            self.open_task_queue()
            self.refresh_documents()
        if failed_count:
            show_message(
                "warning",
                self,
                self.tr("Knowledge Import Failed"),
                self.tr("%1 file(s) could not be queued for import.").replace("%1", str(failed_count)),
            )

    def _open_settings(self) -> None:
        if self._open_knowledge_settings is not None:
            self._open_knowledge_settings()

    def refresh_documents(self) -> None:
        if self._shutdown or not self._active or self._workspace_service is None:
            return
        self._refresh_document_list()
        self._refresh_workspace_status()

    def _next_request_id(self) -> int:
        self._request_sequence += 1
        return self._request_sequence

    def _refresh_document_list(self) -> None:
        if self._documents_request_id is not None:
            self._documents_pending = True
            return
        if self._last_documents is None:
            self._document_state = _DocumentViewportState.LOADING
            self._render_document_state()
        generation = self._lifecycle_generation
        request_id = self._next_request_id()
        task = _DocumentsLoadTask(
            self._workspace_service,
            generation,
            request_id,
        )
        task.signals.finished.connect(self._on_documents_finished)
        self._documents_request_id = request_id
        self._document_tasks[request_id] = task
        self._thread_pool.start(task)

    def _refresh_workspace_status(self) -> None:
        if self._status_request_id is not None:
            self._status_pending = True
            return
        generation = self._lifecycle_generation
        request_id = self._next_request_id()
        task = _StatusLoadTask(
            self._workspace_service,
            generation,
            request_id,
        )
        task.signals.finished.connect(self._on_status_finished)
        self._status_request_id = request_id
        self._status_tasks[request_id] = task
        self._thread_pool.start(task)

    def _on_documents_finished(
        self,
        generation: int,
        request_id: int,
        result: object,
    ) -> None:
        self._document_tasks.pop(request_id, None)
        if request_id != self._documents_request_id:
            return
        self._documents_request_id = None
        if generation != self._lifecycle_generation or not self._active:
            if self._active:
                self._documents_pending = False
                self._refresh_document_list()
            return
        from ...services.knowledge_workspace_service import (
            KnowledgeWorkspaceDocuments,
            KnowledgeWorkspaceDocumentsState,
        )

        if isinstance(result, Exception):
            self._documents_pending = False
            self._document_state = _DocumentViewportState.UNAVAILABLE
            self._render_document_state()
            self._refresh_timer.stop()
            report_exception(result)
            return
        if isinstance(result, KnowledgeWorkspaceDocuments):
            if result.state is KnowledgeWorkspaceDocumentsState.UNAVAILABLE:
                self._document_state = _DocumentViewportState.UNAVAILABLE
            elif result.items:
                self._last_documents = result
                self._document_state = _DocumentViewportState.READY
            else:
                self._last_documents = result
                self._document_state = _DocumentViewportState.EMPTY
        else:
            self._document_state = _DocumentViewportState.UNAVAILABLE
        self._render_document_state()
        if self._documents_pending:
            self._documents_pending = False
            self._refresh_document_list()

    def _on_status_finished(
        self,
        generation: int,
        request_id: int,
        result: object,
    ) -> None:
        self._status_tasks.pop(request_id, None)
        if request_id != self._status_request_id:
            return
        self._status_request_id = None
        if generation != self._lifecycle_generation or not self._active:
            if self._active:
                self._status_pending = False
                self._refresh_workspace_status()
            return
        from ...services.knowledge_workspace_service import KnowledgeWorkspaceStatus

        if isinstance(result, Exception):
            self._status_pending = False
            self._refresh_timer.stop()
            self._status_failed = True
            self._render_status()
            report_exception(result)
            return
        if isinstance(result, KnowledgeWorkspaceStatus):
            self._status_failed = False
            self._last_status = result
        self._render_status()
        if self._status_pending:
            self._status_pending = False
            self._refresh_workspace_status()

    def _render_document_state(self) -> None:
        documents = self._last_documents.items if self._last_documents is not None else ()
        self._documents.show_documents(documents, removing_id=self._removing_document_id)

        has_stale_documents = bool(documents)
        show_documents = (
            self._document_state is _DocumentViewportState.READY
            or (
                self._document_state
                in {
                    _DocumentViewportState.LOADING,
                    _DocumentViewportState.UNAVAILABLE,
                }
                and has_stale_documents
            )
        )
        self._documents.setVisible(show_documents)
        self._empty_state.setVisible(not show_documents)
        if self._document_state in {
            _DocumentViewportState.COLD,
            _DocumentViewportState.LOADING,
        }:
            self._empty_state.setText(self.tr("Loading Knowledge documents…"))
        elif self._document_state is _DocumentViewportState.UNAVAILABLE:
            self._empty_state.setText(
                self.tr("Knowledge content is temporarily unavailable.")
            )
        else:
            self._empty_state.setText(
                self.tr("No Knowledge documents yet. Import a file to get started.")
            )
        self._render_status()

    def _render_status(self) -> None:
        status = self._last_status
        documents_failed = self._document_state is _DocumentViewportState.UNAVAILABLE
        self._refresh_button.setVisible(self._workspace_service is not None and (documents_failed or self._status_failed))
        if documents_failed:
            self._footer_status.setText(self.tr("Knowledge documents could not be loaded."))
            self._refresh_timer.stop()
            return
        if self._status_failed:
            self._footer_status.setText(self.tr("Knowledge status could not be loaded."))
            self._refresh_timer.stop()
            return
        if status is None:
            self._footer_status.setText(self.tr("Loading Knowledge status…"))
            self._refresh_timer.stop()
            return
        self._footer_status.setText(workspace_status_text(status))
        if status.has_active_work and self._active:
            self._refresh_timer.start()
        else:
            self._refresh_timer.stop()

    def _show_document_context_menu(self, position: QPoint) -> None:
        if self._document_lifecycle is None:
            return
        document = self._documents.document_to_delete(position, can_delete=self._removal_task is None)
        if document is not None and self._removal_task is None and confirm_document_removal(self, document.title):
            self._start_document_removal(document)

    def _start_document_removal(
        self,
        document: KnowledgeDocumentSummary,
    ) -> None:
        if self._document_lifecycle is None or self._removal_task is not None:
            return
        self._removing_document_id = document.document_id
        self._render_document_state()
        task = _DocumentRemovalTask(
            self._document_lifecycle,
            self._lifecycle_generation,
            document.document_id,
        )
        task.signals.finished.connect(self._on_document_removal_finished)
        self._removal_task = task
        self._thread_pool.start(task)

    def _on_document_removal_finished(
        self,
        generation: int,
        result: object,
    ) -> None:
        self._removal_task = None
        self._removing_document_id = None
        if not self._active:
            return
        if generation != self._lifecycle_generation:
            self.refresh_documents()
            return
        if isinstance(result, Exception):
            self._render_document_state()
            error_code = getattr(result, "error_code", None)
            if error_code == "knowledge_document_busy":
                text = self.tr(
                    "This document is still being imported or prepared. "
                    "Wait for the task to finish, then try again."
                )
            elif error_code == "knowledge_document_not_found":
                text = self.tr(
                    "This document is no longer in the Knowledge Library."
                )
                self.refresh_documents()
            else:
                text = self.tr("The document could not be deleted.")
            show_message(
                "warning",
                self,
                self.tr("Delete document"),
                text,
            )
            return
        self.refresh_documents()
        if self._queue_dialog is not None and self._queue_dialog.isVisible():
            self._queue_dialog.refresh()

    def retranslate_ui(self) -> None:
        self.setWindowTitle(self.tr("Knowledge Workspace"))
        self._import_button.setText(self.tr("Import documents"))
        self._queue_button.setText(self.tr("Task queue"))
        self._refresh_button.setText(self.tr("Refresh"))
        self._settings_button.setText(self.tr("Settings"))
        self._documents.setHorizontalHeaderLabels(
            [
                self.tr("Document"),
                self.tr("Type"),
                self.tr("Content status"),
                self.tr("Updated"),
            ]
        )
        self._render_document_state()
        self._render_status()
        if self._queue_dialog is not None:
            self._queue_dialog.retranslate_ui()

    def showEvent(self, event) -> None:
        if self._shutdown:
            super().showEvent(event)
            self.hide()
            return
        self._active = True
        self._lifecycle_generation += 1
        if self._last_documents is None:
            self._document_state = _DocumentViewportState.LOADING
            self._render_document_state()
        super().showEvent(event)
        QTimer.singleShot(0, self.refresh_documents)

    def hideEvent(self, event) -> None:
        self._deactivate()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        self._deactivate()
        super().closeEvent(event)

    def _deactivate(self) -> None:
        if self._active:
            self._lifecycle_generation += 1
        self._active = False
        # Keep in-flight reads tracked across hiding/reopening. Their generation
        # expires, but a replacement waits asynchronously for their completion.
        self._documents_pending = False
        self._status_pending = False
        self._refresh_timer.stop()
        if self._queue_dialog is not None:
            self._queue_dialog.hide()

    def shutdown(self) -> None:
        """Quiesce UI-owned tasks before their application services are closed."""
        if self._shutdown:
            return
        self._shutdown = True
        self._deactivate()
        if self._queue_dialog is not None:
            self._queue_dialog.shutdown()
        self._thread_pool.waitForDone()

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)


def _accepted_import_paths(paths: list[str]) -> list[Path]:
    accepted: list[Path] = []
    seen: set[str] = set()
    for raw_path in paths:
        path = Path(raw_path).expanduser().resolve()
        key = str(path).casefold()
        if path.suffix.casefold() not in SUPPORTED_KNOWLEDGE_SUFFIXES or key in seen:
            continue
        seen.add(key)
        accepted.append(path)
    return accepted
