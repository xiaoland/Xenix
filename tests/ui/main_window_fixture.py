from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Callable
from unittest.mock import Mock

from pytestqt.qtbot import QtBot

from tests.ui.pytest_plugin import UiArtifactRegistry
from xenix.services.agent import (
    AgentHarnessStreamEvent,
    TurnSnapshot,
    SubmitUserTurnInput,
)
from xenix.services.agent.chatbot_events import (
    ChatbotEvent,
    ChatbotEventAuthor,
    ChatbotEventKind,
    ChatbotEventStatus,
)
from xenix.services.project_workspace import ProjectWorkspaceService
from xenix.ui.chat_workspace import ConversationServices
from xenix.ui.main_window import MainWindow, WorkbenchWindows
from xenix.ui.workbench_inspector import WorkbenchInspector
from xenix.ui.history import HarnessHistoryAdapter
from xenix.ui.job_center import JobCenterView
from xenix.ui.windows.auxiliary import AuxiliaryWindowCoordinator


@dataclass
class _RecordedSubmission:
    submission: SubmitUserTurnInput
    on_event: Callable[[AgentHarnessStreamEvent], None]
    on_failure: Callable[[str, Exception], None]


class _ControlledExecutor:
    def __init__(self) -> None:
        self.submissions: list[_RecordedSubmission] = []
        self.shutdown_calls = 0

    def start(self, submission, *, stream, on_event, on_failure) -> None:
        self.submissions.append(_RecordedSubmission(submission, on_event, on_failure))

    def shutdown(self) -> None:
        self.shutdown_calls += 1


class _Harness:
    def __init__(self) -> None:
        self.threads = [_thread(102, "Thread A"), _thread(101, "Thread B")]
        self.snapshots = {
            thread.id: _snapshot(thread.id, thread.title, [_text_event(thread.id + 1000, "stable")])
            for thread in self.threads
        }
        self.pause_thread = Mock()
        self.get_thread_snapshot = Mock(side_effect=lambda thread_id: self.snapshots[thread_id])
        self.project_chatbot_events = Mock(side_effect=lambda snapshot: list(snapshot.events))
        self.set_thread_model = Mock(side_effect=self._apply_thread_model)

    def mark_thread_read(self, thread_id: int) -> None:
        next(thread for thread in self.threads if thread.id == thread_id).unread = False

    def record_turn_outcome(self, thread_id: int, *, failed: bool, unread: bool) -> None:
        thread = next((thread for thread in self.threads if thread.id == thread_id), None)
        if thread is not None:
            thread.last_turn_failed, thread.unread = failed, thread.unread or unread

    def _apply_thread_model(self, thread_id: int, fq_model_key: str):
        snapshot = self.snapshots[thread_id]
        snapshot.thread.selected_fq_model_key = fq_model_key
        return snapshot

    def list_threads(self):
        return self.threads


def _thread(thread_id: int, title: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=thread_id, title=title, project_id=None, selected_fq_model_key=None, unread=False, last_turn_failed=False,
    )


def _snapshot(thread_id: int, title: str, events: list[ChatbotEvent] | None = None) -> SimpleNamespace:
    return SimpleNamespace(thread=_thread(thread_id, title), messages=[], events=events or [])


def _text_event(event_id: int, text: str) -> ChatbotEvent:
    return ChatbotEvent(
        id=str(event_id),
        kind=ChatbotEventKind.TEXT,
        author=ChatbotEventAuthor.ASSISTANT,
        status=ChatbotEventStatus.COMPLETED,
        text=text,
        content_blocks=[{"type": "text", "text": text}],
        source_message_ids=[event_id],
    )


def _window(
    qtbot: QtBot, ui_artifacts: UiArtifactRegistry, tmp_path, *, llm_service=None, audit=None, empty=False, account=None,
):
    executor = _ControlledExecutor()
    harness = _Harness()
    if empty:
        harness.threads = []
    llm = llm_service or SimpleNamespace(model_options=lambda: [], default_fq_model_key=lambda: None)
    projects = Mock(spec=ProjectWorkspaceService)
    projects.list_projects.return_value = []
    artifacts = SimpleNamespace(resolve_uri=lambda _uri: None)
    window = MainWindow(
        conversation=ConversationServices(
            session=harness,
            models=llm,
            artifacts=artifacts,
            link_router=Mock(),
            current_locale=lambda: "en_US",
        ),
        history_port=HarnessHistoryAdapter(harness),
        project_workspace=projects,
        windows=WorkbenchWindows(
            inspector=lambda owner: WorkbenchInspector(
                audit or Mock(list_outputs=Mock(return_value=[])),
                artifacts,
                Mock(list_workspace_datasets=Mock(return_value=[])),
                lambda owner: JobCenterView(Mock(list_jobs=Mock(return_value=[])), parent=owner),
                owner,
            ),
            auxiliary=lambda owner: AuxiliaryWindowCoordinator(
            owner, settings_factory=Mock(), knowledge_factory=None,
        ),
        ),
        conversation_executor=executor,
        account=account,
    )
    qtbot.addWidget(window)
    ui_artifacts.register(window, name="main-window-conversation")
    window.show()
    if not empty:
        window._history_panel.open_thread(102)
    return window, harness, executor


def _submit(view, text: str, attachment: Path | None = None) -> None:
    paths: list[str] = []
    if attachment is not None:
        attachment.write_text("a,b\n1,2\n", encoding="utf-8")
        view.composer.add_local_files([str(attachment)])
        paths = [str(attachment.resolve())]
    view.composer.editor.setPlainText(text)
    view.message_submitted.emit(text, paths, "")


def _turn_snapshot(*, snapshot, client_submission_id: str, is_final: bool = False) -> TurnSnapshot:
    return TurnSnapshot(
        client_submission_id=client_submission_id, snapshot=snapshot,
        chatbot_events=snapshot.events, is_final=is_final,
    )


def _snapshot_event(recorded, *, final: bool) -> AgentHarnessStreamEvent:
    return _turn_snapshot(
        client_submission_id=recorded.submission.client_submission_id,
        snapshot=_snapshot(102, "Thread A"), is_final=final,
    )
