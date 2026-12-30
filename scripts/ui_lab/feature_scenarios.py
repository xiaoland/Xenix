"""Synthetic ports for the same feature widgets used by production composition."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace

from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from xenix.services.ai_providers import AIProviderConfig
from xenix.services.paddle_ocr import PaddleOcrState, PaddleOcrStatus
from xenix.ui.design import apply_theme
from xenix.ui.history import HistoryPanel, HistoryThreadSummary
from xenix.ui.settings._card import Card
from xenix.ui.settings.ocr import OcrSettings
from xenix.ui.settings.provider import ProviderSettingsEditor

from .contracts import ScenarioContext, ScenarioHandle, ready_immediately


class _SyntheticHistory:
    def __init__(self) -> None:
        self._threads = [
            HistoryThreadSummary(1, "Quarterly sales overview"),
            HistoryThreadSummary(2, None),
            HistoryThreadSummary(3, "Regional demand forecast"),
        ]

    def list_threads(self) -> Sequence[HistoryThreadSummary]:
        return tuple(self._threads)

    def rename_thread(self, thread_id: int, title: str | None) -> HistoryThreadSummary:
        summary = HistoryThreadSummary(thread_id, title)
        self._threads = [summary if row.id == thread_id else row for row in self._threads]
        return summary

    def move_thread_to_project(self, thread_id: int, project_id: int | None) -> None:
        self._threads = [replace(row, project_id=project_id) if row.id == thread_id else row for row in self._threads]

    def set_thread_pinned(self, thread_id: int, pinned: bool) -> None:
        self._threads = [replace(row, pinned=pinned) if row.id == thread_id else row for row in self._threads]

    def reorder_thread(self, thread_id: int, *, above_id: int | None, below_id: int | None) -> None:
        del thread_id, above_id, below_id

    def mark_thread_read(self, thread_id: int) -> None:
        del thread_id

    def record_turn_outcome(self, thread_id: int, *, failed: bool, unread: bool) -> None:
        del thread_id, failed, unread

    def delete_thread(self, thread_id: int) -> None:
        self._threads = [row for row in self._threads if row.id != thread_id]

    def has_title_provider(self) -> bool:
        return True

    def generate_thread_title(self, thread_id: int) -> str:
        return "Synthetic thread title"


def build_history_populated(_context: ScenarioContext) -> ScenarioHandle:
    panel = HistoryPanel(_SyntheticHistory(), is_thread_running=lambda _thread_id: False)
    panel.refresh(1)
    return ScenarioHandle(panel, ready_immediately, panel.shutdown)


class _SyntheticOcr:
    def workspace_status(self) -> PaddleOcrStatus:
        return PaddleOcrStatus(PaddleOcrState.READY)

    def install(self, progress: Callable[[str], None] | None = None) -> PaddleOcrStatus:
        if progress is not None:
            progress("ready")
        return self.workspace_status()


def build_settings_provider_and_ocr(_context: ScenarioContext) -> ScenarioHandle:
    root = QWidget()
    apply_theme(root)
    layout = QHBoxLayout(root)
    editor = ProviderSettingsEditor([AIProviderConfig(
        key="synthetic", display_name="Synthetic provider",
        base_url="https://synthetic.invalid/v1",
        models=["fast", "reasoning"], embedding_models=["semantic-search"],
    )], root)
    ocr = OcrSettings(_SyntheticOcr())
    layout.addWidget(editor, 2)
    status_column = QVBoxLayout()
    status_column.addWidget(Card(ocr))
    status_column.addStretch(1)
    layout.addLayout(status_column, 1)
    ocr.activate()
    return ScenarioHandle(root, lambda: ocr.status is not None, ocr.shutdown)
