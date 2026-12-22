"""Knowledge-tab index status and rebuild content widget."""

from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QPushButton, QWidget

from ...exceptions import report_exception
from ...services.knowledge_indexes import (
    KnowledgeIndexOverview,
    KnowledgeIndexRequests,
)
from ..design import StatusTone, style_button, style_status, style_text
from ..knowledge_index_status import KnowledgeIndexStatusRequest
from ..knowledge_index_ui import KnowledgeIndexRebuildDialog
from ..semantic_identity import identify


class KnowledgeIndexStatus(QWidget):
    """Knowledge index status presentation plus its status polling and rebuild."""

    def __init__(
        self,
        knowledge_index_service: KnowledgeIndexRequests | None,
        parent: QWidget | None = None,
        *, managed_models: bool = False,
    ) -> None:
        super().__init__(parent)
        self._service = knowledge_index_service
        self._managed_models = managed_models
        self._shutdown = False
        self._active = False
        self._lifecycle_generation = 0
        self._cached_status: KnowledgeIndexOverview | None = None
        self._status_request: KnowledgeIndexStatusRequest | None = None
        self._status_failed = False
        self._refresh_pending = False
        self._index_dialog: KnowledgeIndexRebuildDialog | None = None
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(1_000)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.timeout.connect(self._schedule_status_probe)

        self._title_label = QLabel()
        self._status_label = QLabel()
        self._status_label.setWordWrap(True)
        self._keyword_label = QLabel()
        self._semantic_label = QLabel()
        self._semantic_status = QLabel()
        self._hint = QLabel()
        self._hint.setWordWrap(True)
        style_text(self._hint, "caption")
        self._rebuild_button = QPushButton()
        style_text(self._title_label, "heading")
        style_button(self._rebuild_button)
        identify(self._rebuild_button, "settings.knowledge.indexes.rebuild")

        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setColumnStretch(0, 1)
        layout.setVerticalSpacing(14)
        header = QHBoxLayout()
        header.addWidget(self._title_label, 1)
        header.addWidget(self._rebuild_button)
        layout.addLayout(header, 0, 0, 1, 2)
        layout.addWidget(self._keyword_label, 1, 0)
        layout.addWidget(self._status_label, 1, 1, Qt.AlignmentFlag.AlignRight)
        layout.addWidget(self._semantic_label, 2, 0)
        layout.addWidget(self._semantic_status, 2, 1, Qt.AlignmentFlag.AlignRight)
        layout.addWidget(self._hint, 3, 0, 1, 2)
        self._rebuild_button.clicked.connect(self._open_index_rebuild)
        self.retranslate_ui()

    def activate(self) -> None:
        if self._shutdown:
            return
        self._active = True
        self._lifecycle_generation += 1
        self._render_status()
        self.refresh()

    def deactivate(self) -> None:
        if not self._active:
            return
        self._lifecycle_generation += 1
        self._active = False
        self._refresh_pending = False
        self._refresh_timer.stop()
        if self._status_request is not None and self._status_request.cancel():
            self._status_request = None
        if self._index_dialog is not None:
            self._index_dialog.hide()

    def shutdown(self) -> None:
        if self._shutdown:
            return
        self._shutdown = True
        self.deactivate()

    def refresh(self, *, delay_ms: int = 0) -> None:
        if self._shutdown or not self._active or self._service is None:
            return
        if self._status_request is not None:
            self._refresh_pending = True
            return
        if self._cached_status is None:
            self._status_failed = False
            self._render_status()
        self._refresh_timer.start(max(0, delay_ms))

    def retranslate_ui(self) -> None:
        self._title_label.setText(self.tr("Search indexes"))
        self._keyword_label.setText(self.tr("Keyword search"))
        self._semantic_label.setText(self.tr("Semantic search"))
        self._rebuild_button.setText(QCoreApplication.translate("SettingsDialog", "Rebuild indexes..."))
        self._render_status()

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)

    def _open_index_rebuild(self) -> None:
        if self._service is None:
            return
        if self._index_dialog is None:
            self._index_dialog = KnowledgeIndexRebuildDialog(self._service, self, managed_models=self._managed_models)
            self._index_dialog.submitted.connect(lambda _task_id: self.refresh())
        self._index_dialog.open()

    def _schedule_status_probe(self) -> None:
        if self._shutdown or not self._active or self._service is None:
            return
        if self._status_request is not None:
            self._refresh_pending = True
            return
        generation = self._lifecycle_generation
        request = KnowledgeIndexStatusRequest(generation)
        request.finished.connect(
            self._on_status_finished,
            Qt.ConnectionType.QueuedConnection,
        )
        self._status_request = request
        request.start(self._service)

    def _on_status_finished(self, request: object, generation: int, result: object) -> None:
        if request is not self._status_request:
            return
        self._status_request = None
        if self._shutdown:
            return
        if generation != self._lifecycle_generation or not self._active:
            if self._active:
                self._refresh_pending = False
                self.refresh()
            return

        refresh_pending = self._refresh_pending
        self._refresh_pending = False
        if refresh_pending:
            self.refresh()
            return

        if isinstance(result, KnowledgeIndexOverview):
            self._cached_status = result
            self._status_failed = False
        else:
            self._cached_status = None
            self._status_failed = True
        self._render_status()
        if isinstance(result, Exception):
            report_exception(result)

        if (
            isinstance(result, KnowledgeIndexOverview)
            and result.active_task_status in {"queued", "running"}
        ):
            self.refresh(delay_ms=1_000)

    def _render_status(self) -> None:
        status = self._cached_status
        for widget in (self._keyword_label, self._status_label, self._semantic_label, self._semantic_status):
            widget.setVisible(status is not None)
        self._rebuild_button.setEnabled(status is not None and status.unit_count > 0)
        self._hint.setVisible(status is None or self._managed_models)
        if status is None:
            if self._service is None:
                message = QCoreApplication.translate("SettingsDialog", "Knowledge index service is unavailable")
            elif self._status_failed:
                message = QCoreApplication.translate("SettingsDialog", "Knowledge index status is unavailable")
            else:
                message = QCoreApplication.translate("SettingsDialog", "Checking Knowledge index status")
            self._hint.setText(message)
            return

        tones: dict[str, StatusTone] = {
            "ready": "success", "building": "info", "needs_rebuild": "warning", "needs_attention": "warning",
        }
        for badge, state in ((self._status_label, status.keyword_state), (self._semantic_status, status.text_vector_state)):
            badge.setText(self._translated_index_state(state))
            style_status(badge, tones.get(state, "neutral"))
        if self._managed_models:
            self._hint.setText(
                self.tr("Xenix AI uses credits for text vectors. See Account for usage.")
                if status.vector_configured
                else self.tr("Text vectors require sign-in and an available Xenix AI service. Keyword search works offline.")
            )

    @staticmethod
    def _translated_index_state(state: str) -> str:
        translations = {
            "ready": QCoreApplication.translate("SettingsDialog", "Ready"),
            "building": QCoreApplication.translate("SettingsDialog", "Building"),
            "needs_rebuild": QCoreApplication.translate("SettingsDialog", "Needs rebuild"),
            "unavailable": QCoreApplication.translate("SettingsDialog", "Unavailable"),
            "needs_attention": QCoreApplication.translate("SettingsDialog", "Needs attention"),
        }
        return translations.get(state, QCoreApplication.translate("SettingsDialog", "Unknown status"))
