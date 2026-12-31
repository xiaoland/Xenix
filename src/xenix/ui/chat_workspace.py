"""Chat workspace orchestration between conversation services and widgets.

``ChatWorkspace`` connects the conversation services to the ``HistoryPanel`` and
``ThreadDetailView`` widgets.  ``MainWindow`` owns the window shell, the main-area
layout, top-level navigation, and the widget lifecycle; this ``QObject`` owns the
UI-local turn controller, the submission executor, source-attachment records,
model-picker sync, and the stream/error/service-link marshaling.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from contextlib import nullcontext
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING
from uuid import uuid4

from PySide6.QtCore import QCoreApplication, QObject, QUrl, Signal

from ..exceptions import XenixError, report_exception
from ..services.agent.contracts import (
    AttachmentImportEvent,
    ChatModels,
    ChatSession,
    SubmissionEvent,
    TitleUpdated,
    TurnSnapshot,
    AgentHarnessStreamEvent,
    AttachmentImportStatus,
    SubmitUserTurnInput,
)
from ..services.agent.source_attachments import SourceAttachmentInput
from ..services.dataset_contracts import DatasetAttachmentInput
from ..services.artifact_service import ArtifactReader
from ..services.link_router import LinkRouter
from .chatbot import ComposerAttachmentStatus, ThreadDetailView
from .conversation.execution import SubmissionExecutor, ThreadedSubmissionExecutor
from .conversation.failure_text import failure_text
from .conversation.inputs import ConversationInputs, DraftAttachment, Submission, ThreadInput
from .conversation.queue_panel import QueuedMessage
from .conversation.turn_controller import (
    FailureRecovery,
    StopDisposition,
    TurnAction,
    TurnUpdate,
)
from .conversation_source_files import open_source_file, register_source_attachment
from .conversation_links import ConversationLinks
from .conversation_messages import ConversationMessages
from .conversation_model_selection import ConversationModelSelection
from .conversation_voice import ConversationVoice, VoiceServices
from .history import HistoryPanel
from .motion import reveal

if TYPE_CHECKING:
    from ..consumer_study import ResponseStudy
    from ..consumer_gateway import ConsumerTurn


def _dataset_key(dataset_id: int) -> str:
    return f"dataset:{dataset_id}"


def _submission_stream(
    session: ChatSession, submission: SubmitUserTurnInput, *, turn: ConsumerTurn | None, should_steer: Callable[[], bool],
) -> Iterable[AgentHarnessStreamEvent]:
    """The worker receives only its own turn and steering signal, never a window or a lane lookup."""
    with turn.bind() if turn else nullcontext():
        yield from session.submit_user_turn_stream(submission, should_steer=should_steer)


@dataclass(frozen=True, kw_only=True)
class ConversationServices:
    session: ChatSession
    models: ChatModels
    artifacts: ArtifactReader
    link_router: LinkRouter
    current_locale: Callable[[], str]


class ChatWorkspace(QObject):
    """Own conversation orchestration; never the window shell or widget layout."""

    harness_stream_event = Signal(object)
    harness_failed = Signal(object)
    _harness_failure_received = Signal(str, object)
    artifact_preview_requested = Signal(str)
    turn_finished = Signal()

    def __init__(
        self,
        *,
        services: ConversationServices,
        history_panel: HistoryPanel,
        thread_detail_view: ThreadDetailView,
        conversation_executor: SubmissionExecutor | None = None,
        study: ResponseStudy | None = None,
        admit_chat: Callable[[], bool] | None = None,
        voice: VoiceServices | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._agent_harness_service = services.session
        self._admit_chat = admit_chat
        self._study = study
        if study is not None:
            thread_detail_view.timeline.answer_interacted.connect(
                lambda event: study.action(self.conversation_thread_id, event, "interacted")
            )
            thread_detail_view.timeline.work_opened.connect(
                lambda event: study.action(self.conversation_thread_id, event, "opened_work")
            )
        self._onboarding_draft = False
        self._artifact_service = services.artifacts
        self._current_locale = services.current_locale
        self._history_panel = history_panel
        self._thread_detail_view = thread_detail_view
        self._inputs = ConversationInputs()
        self._closed = False
        self._conversation_executor = conversation_executor or ThreadedSubmissionExecutor()
        self._links = ConversationLinks(services.link_router, thread_detail_view)
        self._messages = ConversationMessages(services.session, thread_detail_view, services.current_locale)
        self._models = ConversationModelSelection(services.session, services.models, thread_detail_view)
        self.voice = ConversationVoice(voice, thread_detail_view, lambda: self._lane, self) if voice else None

        self._thread_detail_view.set_artifact_resolver(self._artifact_service.resolve_uri)
        self._thread_detail_view.message_submitted.connect(self._submit_chat_message)
        self._thread_detail_view.steering_submitted.connect(self._steer_chat_message)
        self._thread_detail_view.message_edit_requested.connect(self._edit_message)
        self._thread_detail_view.message_copy_requested.connect(self._copy_message)
        self._thread_detail_view.message_queue.remove_requested.connect(self._remove_queued_message)
        self._thread_detail_view.message_queue.restore_requested.connect(self._restore_queued_message)
        self._thread_detail_view.message_queue.resume_requested.connect(self._resume_queue)
        self._thread_detail_view.files_attached.connect(self._register_source_attachments)
        self._thread_detail_view.attachment_removed.connect(self._discard_composer_attachment)
        self._thread_detail_view.model_selected.connect(self._update_thread_model)
        self._thread_detail_view.service_link_activated.connect(self._open_conversation_link)
        self._thread_detail_view.source_file_activated.connect(open_source_file)
        self._thread_detail_view.stop_requested.connect(self._request_harness_stop)
        self._history_panel.thread_open_requested.connect(self._open_history_thread)
        self._history_panel.new_thread_requested.connect(self.start_analysis)
        self._history_panel.thread_project_changed.connect(self._on_history_thread_project_changed)
        self._history_panel.thread_deleted.connect(self._on_history_thread_deleted)
        self._harness_failure_received.connect(self._render_harness_error)
        self.harness_stream_event.connect(self._render_harness_stream_event)

    # Public shell surface ---------------------------------------------------

    @property
    def _lane(self) -> ThreadInput:
        return self._inputs.current

    @property
    def conversation_thread_id(self) -> int | None:
        return self._lane.controller.thread_id

    @property
    def conversation_project_id(self) -> int | None:
        return self._lane.project_id

    @property
    def conversation_idle(self) -> bool:
        return self._lane.active is None

    def thread_has_input_work(self, thread_id: int) -> bool:
        lane = self._inputs.threads.get(thread_id)
        return lane is not None and (lane.active is not None or bool(lane.waiting))

    @property
    def composer_attachments(self) -> dict[str, DraftAttachment]:
        return self._lane.draft_records

    def refresh_history(self, *, selected_thread_id: int | None = None) -> None:
        self._history_panel.refresh(selected_thread_id)

    def sync_model_options(self) -> None:
        self._models.refresh(self.conversation_thread_id, self.conversation_idle)

    def _update_thread_model(self, model_key: str) -> None:
        self._models.select(self.conversation_thread_id, self.conversation_idle, model_key)

    def retranslate_ui(self) -> None:
        self._links.retranslate_ui()

    def pause_hosted_chats(self) -> None:
        for lane in self._inputs.threads.values():
            if lane.active and lane.active.turn:
                lane.active.turn.stop()
            if lane.active or lane.waiting:
                lane.set_paused(True)
        self._render_queue()

    def shutdown(self) -> None:
        self._closed = True
        if self.voice:
            self.voice.shutdown()
        if self._admit_chat:
            self.pause_hosted_chats()
        self._inputs.shutdown()
        self._conversation_executor.shutdown()
        self._links.shutdown()

    # Submission and source attachments --------------------------------------

    def _submit_chat_message(self, text: str, file_paths: list[str], fq_model_key: str) -> None:
        self._accept_message(text, file_paths, fq_model_key, steer=False)

    def _steer_chat_message(self, text: str, file_paths: list[str], fq_model_key: str) -> None:
        self._accept_message(text, file_paths, fq_model_key, steer=True)

    def _accept_message(self, text: str, file_paths: list[str], fq_model_key: str, *, steer: bool) -> None:
        if self._admit_chat and not self._admit_chat():
            return
        attachments = [self._lane.draft_records.get(key) for key in file_paths]
        if any(attachment is None for attachment in attachments):
            return
        if self.conversation_thread_id is None:
            try:
                snapshot = self._agent_harness_service.create_thread(
                    interface_locale=self._current_locale(), project_id=self._lane.project_id,
                    onboarding=self._onboarding_draft,
                )
            except XenixError as exc:
                self._thread_detail_view.show_operation_error(str(exc))
                return
            thread_id = snapshot.thread.id
            self._onboarding_draft = False
            self._inputs.promote_draft(thread_id)
            self._thread_detail_view.set_draft_view(False)
            self.conversation_changed.emit(thread_id)
        entry = Submission(SubmitUserTurnInput(
            thread_id=self.conversation_thread_id,
            text=text,
            source_attachments=[item for item in attachments if isinstance(item, SourceAttachmentInput)],
            dataset_attachments=[item for item in attachments if isinstance(item, DatasetAttachmentInput)],
            fq_model_key=fq_model_key or None,
            interface_locale=self._current_locale(),
            client_submission_id=uuid4().hex,
        ), steering=steer)
        self._thread_detail_view.clear_operation_notification()
        self._lane.set_paused(False)
        if self._lane.can_submit_draft:
            entry.holding_draft = True
            self._start_submission(self._lane, entry)
            return
        self._clear_submitted_draft(entry)
        self._enqueue(self._lane, entry)

    def _register_source_attachments(self, file_paths: list[str]) -> None:
        for file_path in file_paths:
            register_source_attachment(self._thread_detail_view, self._lane.draft_records, file_path)

    def _start_submission(self, lane: ThreadInput, entry: Submission) -> None:
        submission_id = entry.input.client_submission_id
        assert submission_id is not None
        if not self._inputs.begin(lane, entry):
            return
        self._history_panel.sync_running()
        if self._admit_chat and entry.input.thread_id is not None:
            from ..consumer_gateway import ConsumerTurn

            entry.turn = ConsumerTurn(entry.input.thread_id)
            if self._study:
                self._study.begin(submission_id, entry.turn.trace_id, entry.input.thread_id,
                                  entry.edit_message_id, queued=not entry.holding_draft)
        if lane is self._lane:
            if entry.holding_draft:
                self._thread_detail_view.begin_composer_submission(entry.paths)
            else:
                self._thread_detail_view.set_running(True)
        try:
            self._conversation_executor.start(
                entry.input,
                stream=partial(
                    _submission_stream, self._agent_harness_service,
                    turn=entry.turn, should_steer=lane.steer_requested.is_set,
                ),
                on_event=self.harness_stream_event.emit,
                on_failure=self._harness_failure_received.emit,
            )
        except Exception as exc:
            self._render_harness_error(submission_id, exc)

    def _enqueue(self, lane: ThreadInput, entry: Submission) -> None:
        lane.enqueue(entry)
        self._render_queue()
        self._drain_queue(lane)

    def _drain_queue(self, lane: ThreadInput) -> None:
        while not self._closed and (entry := lane.take_next(selected=lane is self._lane)) is not None:
            self._render_queue()
            if entry.edit_message_id is not None:
                # The modal dialog may process Qt callbacks. Keep this lane
                # occupied until its freshly observed suffix is confirmed.
                lane.active = entry
                try:
                    accepted = self._messages.confirm_edit(lane.controller.thread_id, entry, self._edit_confirmation_text)
                finally:
                    lane.active = None
                if not accepted:
                    continue
            self._start_submission(lane, entry)
            return

    def _edit_confirmation_text(self, count: int) -> str:
        return self.tr("Saving will remove %n later conversation record(s) and send the edited message.", "", count)

    def _render_queue(self) -> None:
        self._thread_detail_view.message_queue.set_messages(tuple(
            QueuedMessage(
                entry.input.client_submission_id or "", entry.input.text,
                len(entry.paths) + len(entry.input.dataset_attachments),
                entry.steering, entry.edit_message_id is not None, entry.failure,
            )
            for entry in self._lane.waiting
        ), paused=self._lane.paused)

    def _remove_queued_message(self, submission_id: str) -> None:
        self._lane.remove(submission_id)
        self._render_queue()

    def _restore_queued_message(self, submission_id: str) -> None:
        entry = next((item for item in self._lane.waiting if item.input.client_submission_id == submission_id), None)
        if entry is None or entry.edit_message_id is not None:
            return
        editor = self._thread_detail_view.composer.editor
        if not editor.isEnabled():
            return
        if entry.input.text:
            if editor.toPlainText():
                editor.appendPlainText(entry.input.text)
            else:
                editor.setPlainText(entry.input.text)
        self._thread_detail_view.composer.add_local_files(entry.paths)
        for dataset in entry.input.dataset_attachments:
            self.attach_dataset(dataset)
        self._remove_queued_message(submission_id)
        editor.setFocus()

    def _resume_queue(self) -> None:
        if self._admit_chat and not self._admit_chat():
            return
        self._lane.set_paused(False)
        self._render_queue()
        self._drain_queue(self._lane)

    def _clear_submitted_draft(self, entry: Submission) -> None:
        for path in entry.paths:
            self._lane.draft_records.pop(path, None)
        for dataset in entry.input.dataset_attachments:
            self._lane.draft_records.pop(_dataset_key(dataset.dataset_id), None)
        self._thread_detail_view.acknowledge_composer_submission()

    def _copy_message(self, message_id: int) -> None:
        if self._messages.copy(self.conversation_thread_id, message_id) and self._study:
            self._study.action(self.conversation_thread_id, message_id, "copied")

    def _edit_message(self, message_id: int) -> None:
        if self._admit_chat and not self._admit_chat():
            return
        lane = self._lane
        entry = self._messages.edit(lane.controller.thread_id, message_id)
        if entry is not None:
            lane.set_paused(False)
            self._enqueue(lane, entry)

    def attach_dataset(self, dataset: DatasetAttachmentInput) -> None:
        composer = self._thread_detail_view.composer
        if composer.editor.isEnabled():
            key = _dataset_key(dataset.dataset_id)
            self._lane.draft_records[key] = dataset
            composer.attach_dataset(key, dataset.name)

    def _discard_composer_attachment(self, file_path: str) -> None:
        self._lane.draft_records.pop(file_path, None)

    # Stream and error rendering ---------------------------------------------

    def _render_harness_stream_event(self, event: AgentHarnessStreamEvent) -> None:
        if self._closed:
            return
        if isinstance(event, TitleUpdated):
            if event.thread_id == self.conversation_thread_id:
                self.refresh_history(selected_thread_id=self.conversation_thread_id)
            return
        submission_id = event.client_submission_id
        lane = self._inputs.owner(submission_id)
        if lane is None or lane.active is None:
            return
        entry = lane.active
        previous_thread_id = lane.controller.thread_id
        update = lane.controller.route(event)
        if update.action is TurnAction.IGNORE:
            return
        if lane is self._lane:
            if previous_thread_id is None and update.action is TurnAction.ATTACHMENT:
                self.conversation_changed.emit(lane.controller.thread_id)
            self._render_active_event(event, update, entry)

        if self._study:
            if isinstance(event, TurnSnapshot):
                if event.is_final:
                    self._study.finish(
                        submission_id, entry.input, event.chatbot_events, stopped=entry.stopped,
                        visible=lane is self._lane and self._thread_detail_view.isVisible()
                            and self._thread_detail_view.window().isActiveWindow(),
                    )
            elif not isinstance(event, AttachmentImportEvent):
                self._study.activity(submission_id)
        if update.acknowledge_composer:
            entry.holding_draft = False
        if update.action is TurnAction.FINAL_SNAPSHOT:
            self._record_turn_outcome(lane, entry, failed=False)
            self._finish_submission(lane, submission_id)

    def _render_active_event(
        self, event: SubmissionEvent, update: TurnUpdate, entry: Submission,
    ) -> None:
        if isinstance(event, AttachmentImportEvent):
            if update.attachment_index is not None and entry.holding_draft:
                path = entry.paths[update.attachment_index]
                status = (
                    ComposerAttachmentStatus.PENDING if event.attachment_import.status is AttachmentImportStatus.PENDING
                    else ComposerAttachmentStatus.FAILED
                )
                self._thread_detail_view.set_attachment_status(path, status)
            return
        if isinstance(event, TurnSnapshot):
            if (update.acknowledge_composer or update.action is TurnAction.FINAL_SNAPSHOT) and entry.holding_draft:
                self._clear_submitted_draft(entry)
                self._thread_detail_view.abort_composer_submission()
            if update.acknowledge_composer:
                self._thread_detail_view.set_running(True)
            self._thread_detail_view.render_events(event.chatbot_events)
            if update.acknowledge_composer:
                self._thread_detail_view.timeline.reveal_submission()
            if update.action is TurnAction.FINAL_SNAPSHOT:
                self._thread_detail_view.set_running(False)
            self.conversation_changed.emit(event.snapshot.thread.id)
            self.refresh_history(selected_thread_id=event.snapshot.thread.id)
            return
        if update.activate_running:
            self._thread_detail_view.set_running(True)
        self._thread_detail_view.apply_chatbot_event(event.chatbot_event)

    def _render_harness_error(self, submission_id: str, failure: object) -> None:
        lane = self._inputs.owner(submission_id)
        if lane is None or lane.active is None:
            return
        recovery = lane.fail(submission_id, failure_text(failure), hosted=self._admit_chat is not None)
        if recovery is FailureRecovery.IGNORE:
            return
        if self._study:
            self._study.finish(submission_id, lane.active.input, [], failed=True, stopped=lane.active.stopped, visible=False)
        self._record_turn_outcome(lane, lane.active, failed=True)
        if lane is self._lane:
            self._thread_detail_view.hide_thinking_indicator()
            if recovery is FailureRecovery.RESTORE_SNAPSHOT:
                self._restore_stable_message_view()
            self._thread_detail_view.abort_composer_submission()
            self._thread_detail_view.show_submission_error(failure_text(failure))
            self._thread_detail_view.set_running(False)
            self.harness_failed.emit(failure)
        if isinstance(failure, Exception) and not isinstance(failure, XenixError):
            report_exception(failure)
        self._finish_submission(lane, submission_id)

    def _record_turn_outcome(self, lane: ThreadInput, entry: Submission, *, failed: bool) -> None:
        """A stopped turn is neither a failure nor news to the person who stopped it."""
        thread_id = lane.controller.thread_id
        if thread_id is None:
            return
        view = self._thread_detail_view
        # Another main page (Projects) hides the conversation even while its lane stays selected.
        open_now = lane is self._lane and view.isVisibleTo(view.window())
        self._history_panel.record_turn_outcome(
            thread_id, failed=failed and not entry.stopped, unread=not entry.stopped and not open_now,
        )

    def _finish_submission(self, lane: ThreadInput, submission_id: str) -> None:
        self._inputs.finish(submission_id)
        self._render_queue()
        self._drain_queue(lane)
        self._history_panel.sync_running()
        self.turn_finished.emit()

    def _restore_stable_message_view(self) -> None:
        if self.conversation_thread_id is None:
            self._thread_detail_view.clear_messages()
            return
        try:
            snapshot = self._agent_harness_service.get_thread_snapshot(self.conversation_thread_id)
        except Exception as exc:
            report_exception(exc)
            self._thread_detail_view.clear_messages()
            return
        self._thread_detail_view.render_events(self._agent_harness_service.project_chatbot_events(snapshot))

    # Service link activation ------------------------------------------------

    def _open_conversation_link(self, uri: str) -> None:
        if QUrl(uri).scheme() == "artifact":
            self.artifact_preview_requested.emit(uri)
        else:
            self._links.activate(uri, self.conversation_thread_id)

    # Tool actions and stop --------------------------------------------------

    def refresh_interactive_answers(self) -> None:
        self._thread_detail_view.timeline.refresh_answer_preference()
        if self.conversation_thread_id is not None and self.conversation_idle:
            snapshot = self._agent_harness_service.get_thread_snapshot(self.conversation_thread_id)
            self._thread_detail_view.render_events(self._agent_harness_service.project_chatbot_events(snapshot))

    def open_thread(self, thread_id: int) -> None:
        try:
            self._open_history_thread(thread_id)
        except XenixError as exc:
            self._thread_detail_view.show_operation_error(str(exc))
        else:
            self.refresh_history(selected_thread_id=thread_id)

    def open_artifact(self, uri: str) -> None:
        self._links.activate(uri, self.conversation_thread_id)

    def _request_harness_stop(self) -> None:
        disposition = self._lane.controller.stop_disposition()
        if disposition is StopDisposition.PREPARING:
            self._thread_detail_view.show_operation_error(
                QCoreApplication.translate(
                    "MainWindow", "The submitted message is being prepared and cannot be stopped."
                )
            )
            return
        thread_id = self.conversation_thread_id
        if disposition is StopDisposition.NO_THREAD or thread_id is None:
            return
        try:
            self._agent_harness_service.pause_thread(thread_id)
        except Exception as exc:
            if not isinstance(exc, XenixError):
                report_exception(exc)
            self._thread_detail_view.show_operation_error(str(exc))
            return
        turn = self._lane.active.turn if self._lane.active else None
        if turn:
            turn.stop()
        if self._lane.active:
            self._lane.active.stopped = True
        self._lane.controller.mark_paused(thread_id)
        self._lane.set_paused(True)
        self._render_queue()
        self._thread_detail_view.hide_thinking_indicator()
        self._thread_detail_view.set_running(False)
        status = QCoreApplication.translate("MainWindow", "Stopped.")
        if turn and turn.request_id:
            status += " " + self.tr("Check Usage in Account for request {id}.").format(id=turn.request_id)
        self._thread_detail_view.show_operation_status(status)

    # Thread lifecycle -------------------------------------------------------

    def start_analysis(self, project_id: int | None = None) -> None:
        # Only the very first conversation is guided: its draft rotates example requests
        # and its first message creates a Getting Started thread.
        onboarding = not self._history_panel.threads
        self._onboarding_draft = onboarding
        self._history_panel.clear_active_thread()
        self._select_conversation_thread(None, project_id=project_id)
        self._thread_detail_view.clear_messages()
        self._thread_detail_view.set_draft_view(True, onboarding=onboarding)
        self._thread_detail_view.composer.editor.setFocus()
        reveal(self._thread_detail_view.composer)

    def choose_draft_project(self, project_id: int | None) -> None:
        if self.conversation_thread_id is None:
            self._lane.project_id = project_id
            self.conversation_changed.emit(None)

    def _open_history_thread(self, thread_id: int) -> None:
        switching = thread_id != self.conversation_thread_id and self._thread_detail_view.isVisible()
        snapshot = self._agent_harness_service.get_thread_snapshot(thread_id)
        self._select_conversation_thread(thread_id, project_id=snapshot.thread.project_id)
        self._thread_detail_view.set_draft_view(False)
        self._history_panel.mark_read(thread_id)
        self._models.from_snapshot(snapshot)
        self._thread_detail_view.render_events(self._agent_harness_service.project_chatbot_events(snapshot))
        if switching:
            reveal(self._thread_detail_view.timeline)
        self._drain_queue(self._lane)

    conversation_changed = Signal(object)
    conversation_selected = Signal()

    def _select_conversation_thread(self, thread_id: int | None, *, project_id: int | None = None) -> None:
        previous = self._lane
        lane = self._inputs.select(thread_id, project_id)
        if previous is not lane:
            self._switch_composer_draft(previous, lane)
        self.conversation_changed.emit(thread_id)
        self.conversation_selected.emit()
        self._thread_detail_view.clear_operation_notification()
        if lane.active is None or not lane.active.holding_draft:
            self._thread_detail_view.abort_composer_submission()
            self._thread_detail_view.set_running(lane.active is not None and not lane.paused)
        self._render_queue()
        if self.voice:
            self.voice.lane_changed()

    def _switch_composer_draft(self, previous: ThreadInput, lane: ThreadInput) -> None:
        composer = self._thread_detail_view.composer
        previous.leave_view(
            composer.editor.toPlainText(), tuple(composer.attachment_states.values()), composer.selected_fq_model_key(),
        )
        composer.restore_draft(lane.draft_text, lane.draft_states)
        self._models.restore_draft(lane.draft_model)

    def _on_history_thread_project_changed(self, thread_id: int, project_id: int | None) -> None:
        lane = self._inputs.threads.get(thread_id)
        if lane is not None:
            lane.project_id = project_id
            if lane is self._lane:
                self.conversation_changed.emit(thread_id)

    def _on_history_thread_deleted(self, thread_id: int) -> None:
        if self.voice:
            self.voice.forget(self._inputs.threads.get(thread_id))
        self._inputs.forget(thread_id)
        if self.conversation_thread_id != thread_id:
            self.refresh_history(selected_thread_id=self.conversation_thread_id)
            return
        self.start_analysis()
        self.refresh_history()
        first_thread_id = self._history_panel.first_thread_id
        if first_thread_id is not None:
            self._history_panel.open_thread(first_thread_id)
