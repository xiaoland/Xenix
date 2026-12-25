"""Live Agent coordination over the canonical LLM Conversation boundary.

The Harness owns application work around a conversation: attachment import,
stream/event projection and the decision to continue sampling after a Tool
Result.  It neither persists conversation state nor dispatches tools.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from queue import SimpleQueue
from typing import Generator, Iterator
from uuid import uuid4

from ...exceptions import ValidationError, report_exception
from ...observability import start_span
from ..dataset_contracts import DatasetAttachmentInput
from ..dataset_materialization import DatasetBatch
from ..dataset_service import DatasetService
from ..llm import (
    AppendUserMessageInput,
    CanonicalMessageBlock,
    ConversationSnapshot,
    CreateConversationThreadInput,
    DatasetBlock,
    LLMConversationService,
    SubmissionClaim,
    TextBlock,
)
from ..llm.providers import AgentProvider
from ..llm.service import LLMModelOption, LLMService
from ..storage.models import ConversationThreadRow, default_agent_thread_system_prompt
from .. import answer_ui
from .chat_projection import ChatProjection
from .chatbot_events import (
    ChatbotEvent,
)
from .onboarding import onboarding_system_prompt, onboarding_title
from .contracts import (
    AgentHarnessStreamEvent,
    AttachmentImportEvent,
    AttachmentImportProgress,
    AttachmentImportStatus,
    MessageDraft,
    SubmitUserTurnInput,
    TitleUpdated,
    TurnSnapshot,
)
from .sampling_loop import SamplingLoop
from .source_attachments import stage_source_attachment

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class _InitialTitleTask:
    """A non-durable title side task whose outcome is safe to drop."""

    completed: threading.Event
    outcomes: SimpleQueue[ConversationSnapshot | None]

    def result(self) -> ConversationSnapshot | None:
        self.completed.wait()
        return self.outcomes.get()


class AgentHarnessService:
    """Thin, process-local coordination facade for the Agent UI."""

    def __init__(
        self,
        *,
        conversation_service: LLMConversationService,
        provider: AgentProvider | None = None,
        llm_service: LLMService | None = None,
        dataset_service: DatasetService | None = None,
        tool_name_scope_provider: Callable[[ConversationSnapshot], tuple[str, ...] | None] | None = None,
    ) -> None:
        self._conversation_service = conversation_service
        self._llm_service = llm_service
        self._dataset_service = dataset_service
        self._projection = ChatProjection(conversation_service, dataset_service)
        self._sampling = SamplingLoop(conversation_service, self._projection, provider, tool_name_scope_provider)

    def create_thread(
        self,
        title: str | None = None,
        fq_model_key: str | None = None,
        interface_locale: str | None = None,
        *,
        project_id: int | None = None,
        onboarding: bool = False,
    ) -> ConversationSnapshot:
        selected = self._resolve_fq_model_key(fq_model_key, None)
        system_prompt = (
            default_agent_thread_system_prompt(interface_locale) + answer_ui.INSTRUCTIONS
            if answer_ui.runtime_available() else None
        )
        if onboarding:
            system_prompt = onboarding_system_prompt(system_prompt or default_agent_thread_system_prompt(interface_locale))
            title = title or onboarding_title(interface_locale)
        return self._conversation_service.create_thread(
            CreateConversationThreadInput(
                title=title,
                project_id=project_id,
                system_prompt=system_prompt,
                interface_locale=interface_locale,
                selected_fq_model_key=selected,
            )
        )

    def list_threads(self) -> list[ConversationThreadRow]:
        return self._conversation_service.list_threads()

    def rename_thread(self, thread_id: int, title: str | None) -> ConversationSnapshot:
        return self._conversation_service.rename_thread(thread_id, title)

    def move_thread_to_project(self, thread_id: int, project_id: int | None) -> None:
        self._conversation_service.move_thread_to_project(thread_id, project_id)

    def set_thread_pinned(self, thread_id: int, pinned: bool) -> None:
        self._conversation_service.set_thread_pinned(thread_id, pinned)

    def reorder_thread(self, thread_id: int, *, above_id: int | None, below_id: int | None) -> None:
        self._conversation_service.reorder_thread(thread_id, above_id=above_id, below_id=below_id)

    def mark_thread_read(self, thread_id: int) -> None:
        self._conversation_service.mark_thread_read(thread_id)

    def record_turn_outcome(self, thread_id: int, *, failed: bool, unread: bool) -> None:
        self._conversation_service.record_turn_outcome(thread_id, failed=failed, unread=unread)

    def delete_thread(self, thread_id: int) -> None:
        self._conversation_service.delete_thread(thread_id)

    def get_thread_snapshot(self, thread_id: int) -> ConversationSnapshot:
        return self._conversation_service.get_thread_snapshot(thread_id)

    def message_draft(self, thread_id: int, message_id: int) -> MessageDraft:
        return self._projection.message_draft(thread_id, message_id)

    def list_llm_model_options(self) -> list[LLMModelOption]:
        return self._conversation_service.model_options() if self._llm_service is not None else []

    def default_fq_model_key(self) -> str | None:
        return self._conversation_service.default_fq_model_key() if self._llm_service is not None else None

    def set_thread_model(self, thread_id: int, fq_model_key: str) -> ConversationSnapshot:
        return self._conversation_service.set_thread_model(thread_id, fq_model_key)

    def project_chatbot_events(self, snapshot: ConversationSnapshot) -> list[ChatbotEvent]:
        return self._projection.events(snapshot)

    def set_provider(self, provider: AgentProvider | None) -> None:
        self._sampling.provider = provider

    def has_thread_title_provider(self) -> bool:
        return self._conversation_service.has_thread_title_model()

    def generate_thread_title(self, thread_id: int) -> str:
        return self._conversation_service.generate_thread_title(thread_id)

    def pause_thread(self, thread_id: int) -> None:
        """Pause future sampling for one Thread without cancelling a Tool.

        Pending-message cancellation remains an internal cleanup capability.  A
        user-facing Stop targets the Thread because the pending Message id is
        only a provisional correlation and may already have been replaced by a
        terminal Tool Result before the next sample is admitted.
        """

        self._conversation_service.pause_thread(thread_id)

    def is_thread_paused(self, thread_id: int) -> bool:
        return self._conversation_service.is_thread_paused(thread_id)

    def cancel_sampling(self, pending_message_id: int) -> None:
        self._sampling.cancel_sampling(pending_message_id)

    def submit_user_turn(self, input_data: SubmitUserTurnInput) -> ConversationSnapshot:
        final: ConversationSnapshot | None = None
        for event in self.submit_user_turn_stream(input_data):
            if isinstance(event, (TurnSnapshot, TitleUpdated)):
                final = event.snapshot
        if final is None:
            raise ValidationError("LLM sampling did not produce a conversation snapshot.")
        return final

    def submit_user_turn_stream(
        self,
        input_data: SubmitUserTurnInput,
        *,
        should_steer: Callable[[], bool] | None = None,
    ) -> Iterator[AgentHarnessStreamEvent]:
        """Submit one turn under the production trace boundary used by benchmarks."""

        with start_span(
            "agent.harness.submit_user_turn",
            {
                "gen_ai.operation.name": "invoke_agent",
                "gen_ai.request.model": input_data.fq_model_key or "thread_default",
                "gen_ai.conversation.id": input_data.thread_id or "new",
                "agent.attachment.dataset.count": len(input_data.dataset_attachments),
                "agent.attachment.source.count": len(input_data.source_attachments),
            },
        ):
            yield from self._submit_user_turn_stream(input_data, should_steer=should_steer)

    def _submit_user_turn_stream(
        self,
        input_data: SubmitUserTurnInput,
        *,
        should_steer: Callable[[], bool] | None,
    ) -> Iterator[AgentHarnessStreamEvent]:
        self._validate_submission(input_data)
        thread_id = input_data.thread_id
        if thread_id is None:
            thread_id = self.create_thread(
                fq_model_key=input_data.fq_model_key,
                interface_locale=input_data.interface_locale,
            ).thread.id
        submission_id = (input_data.client_submission_id or uuid4().hex).strip()
        claim = self._conversation_service.claim_user_submission(
            thread_id=thread_id,
            client_submission_id=submission_id,
        )
        if claim.existing_message_id is not None:
            # Return the existing snapshot without replaying the submission.
            snapshot = self.get_thread_snapshot(thread_id)
            yield TurnSnapshot(
                client_submission_id=submission_id,
                snapshot=snapshot,
                chatbot_events=self.project_chatbot_events(snapshot),
                is_final=True,
            )
            return
        title_task: _InitialTitleTask | None = None
        try:
            thread = self.get_thread_snapshot(thread_id).thread
            current = thread.selected_fq_model_key
            selected = self._resolve_fq_model_key(input_data.fq_model_key, current)
            if self._llm_service is not None and not selected:
                raise ValidationError("No chat model is configured.")
            if selected and selected != current:
                self._conversation_service.set_thread_model(thread_id, selected)
            snapshot = yield from self._append_turn(input_data, thread, claim)

            yield TurnSnapshot(
                client_submission_id=submission_id,
                snapshot=snapshot,
                chatbot_events=self.project_chatbot_events(snapshot),
            )
            first_user_message_id = snapshot.messages[-1].id
            for event in self._sampling.run(
                thread_id,
                first_user_message_id,
                client_submission_id=submission_id,
                should_steer=should_steer,
            ):
                if event.is_final:
                    self._conversation_service.release_user_submission_claim(claim)
                yield event
                # Resuming after the real Thinking event guarantees that the
                # append acknowledgement and pending sampling Message already
                # exist before title-model I/O starts.
                if title_task is None and claim.initial_title_eligible and event.kind == "thinking":
                    title_task = self._start_initial_title_task(
                        claim=claim,
                        first_user_message_id=first_user_message_id,
                        appended_snapshot=snapshot,
                    )
        finally:
            self._conversation_service.release_user_submission_claim(claim)

        if title_task is not None and title_task.result() is not None:
            # Re-read after sampling so title completion cannot replay a placeholder.
            titled_snapshot = self._sampling.snapshot_if_thread_exists(thread_id)
            if titled_snapshot is not None:
                yield TitleUpdated(snapshot=titled_snapshot)

    def _append_turn(
        self,
        request: SubmitUserTurnInput,
        thread: ConversationThreadRow,
        claim: SubmissionClaim,
    ) -> Generator[AttachmentImportEvent, None, ConversationSnapshot]:
        def append(datasets: list[DatasetAttachmentInput], batch: DatasetBatch | None = None) -> ConversationSnapshot:
            return self._conversation_service.append_user_message(
                AppendUserMessageInput(
                    thread_id=thread.id,
                    client_submission_id=claim.client_submission_id,
                    content_blocks=self._user_content_blocks(request.text, datasets),
                    replacement=request.replacement,
                ),
                expected_frontier_id=claim.expected_frontier_id,
                attachments=batch,
            )

        if not request.source_attachments:
            return append(request.dataset_attachments)
        if self._dataset_service is None:
            raise ValidationError("Source attachment import requires the dataset service.")

        def progress(index: int, status: AttachmentImportStatus) -> AttachmentImportEvent:
            return AttachmentImportEvent(
                thread_id=thread.id,
                client_submission_id=claim.client_submission_id,
                attachment_import=AttachmentImportProgress(source_index=index, status=status),
            )

        items = list(request.dataset_attachments)
        with self._dataset_service.prepare_batch() as batch:
            for index, source in enumerate(request.source_attachments):
                yield progress(index, AttachmentImportStatus.PENDING)
                try:
                    items.extend(stage_source_attachment(batch, source, project_id=thread.project_id))
                except Exception:
                    yield progress(index, AttachmentImportStatus.FAILED)
                    raise
            return append(items, batch)

    def _validate_submission(self, input_data: SubmitUserTurnInput) -> None:
        if (
            not input_data.text.strip()
            and not input_data.dataset_attachments
            and not input_data.source_attachments
            and input_data.replacement is None
        ):
            raise ValidationError("A conversation message needs text or at least one attachment.")
        if input_data.thread_id is not None:
            self.get_thread_snapshot(input_data.thread_id)

    def _resolve_fq_model_key(self, requested: str | None, current: str | None) -> str | None:
        selected = (requested or current or "").strip() or None
        if selected and self._llm_service is not None:
            return self._conversation_service.validate_fq_model_key(selected)
        if selected is None and self._llm_service is not None:
            return self._conversation_service.default_fq_model_key()
        return selected

    def _start_initial_title_task(
        self,
        *,
        claim: SubmissionClaim,
        first_user_message_id: int,
        appended_snapshot: ConversationSnapshot,
    ) -> _InitialTitleTask:
        completed = threading.Event()
        outcomes: SimpleQueue[ConversationSnapshot | None] = SimpleQueue()

        def run() -> None:
            snapshot: ConversationSnapshot | None = None
            try:
                snapshot = self._conversation_service.auto_title_initial_thread(
                    claim=claim,
                    first_user_message_id=first_user_message_id,
                    appended_snapshot=appended_snapshot,
                )
            except Exception as exc:
                report_exception(exc)
                # Automatic naming is metadata.  It must never surface as a
                # failure of an already-acknowledged conversation exchange.
                LOGGER.warning("Initial Thread title update failed: %s", exc.__class__.__name__)
            finally:
                outcomes.put(snapshot)
                completed.set()

        threading.Thread(target=run, name="xenix-initial-thread-title", daemon=True).start()
        return _InitialTitleTask(completed=completed, outcomes=outcomes)

    @staticmethod
    def _user_content_blocks(
        text: str,
        datasets: list[DatasetAttachmentInput],
    ) -> list[CanonicalMessageBlock]:
        blocks: list[CanonicalMessageBlock] = [TextBlock(text.strip())] if text.strip() else []
        blocks.extend(
            DatasetBlock(
                dataset_id=item.dataset_id,
                name=item.name,
                row_count=item.row_count,
                column_count=item.column_count,
            )
            for item in datasets
        )
        return blocks
