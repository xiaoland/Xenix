"""Canonical Conversation authority owned by the LLM boundary.

The service is intentionally the only production holder of the writer
capability.  It accepts immutable commands, keeps incomplete model output in
memory, and commits a complete LLM emission (including every Tool Result) or
nothing at all.

Data models live in ``conversation_models`` and title generation in
``conversation_titles`` so this module stays the narrow canonical writer.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, nullcontext
from typing import Protocol

from sqlalchemy.orm import sessionmaker
from sqlmodel import Session

from ...exceptions import NotFoundError, ValidationError
from ...observability import (
    LLMUsageObservability,
    NullLLMUsageObservability,
)
from ..storage.models import (
    ConversationMessageKind,
    ConversationMessageRow,
    ConversationThreadRow,
    default_agent_thread_system_prompt,
)
from ..storage.repositories import ProjectRepository
from .conversation_messages import (
    build_provider_messages,
    validate_user_append_messages,
)
from .conversation_models import (
    AppendUserMessageInput,
    ConversationLiveEvent,
    ConversationSnapshot,
    ConversationUsageOverview,
    CreateConversationThreadInput,
    PendingSampling,
    SubmissionClaim,
    ThreadPausedError,
    _utc_now,
)
from .conversation_runtime import ConversationRuntime
from .conversation_titles import ThreadTitles
from .conversation_usage import query_usage_overviews
from .messages import (
    SourceAttachmentBlock,
    blocks_to_json,
    normalize_message_blocks,
)
from .providers import (
    AgentProvider,
    LLMRetryEvent,
    ProviderMessage,
    ProviderResponse,
    ProviderStreamEvent,
)
from .sampling_exchanges import SamplingExchanges
from .service import LLMModelOption, LLMService
from .tool_protocol import (
    ToolScope,
)
from .tool_registry import (
    AgentToolRegistry,
)

LOGGER = logging.getLogger(__name__)


class PreparedAttachments(Protocol):
    """Attachment owner registers files only for an accepted, non-duplicate message."""

    def register_in(self, session: Session) -> AbstractContextManager[None]:
        """Stage registrations in the writer's transaction. Retain files only after its commit returns."""
        ...


class LLMConversationService:
    """Deep Conversation facade and sole canonical writer.

    Provider and Tool I/O deliberately run outside a Thread gate.  Every
    callback re-enters through the pending-message compare-and-swap below.
    """

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        llm_service: LLMService | None = None,
        tool_registry: AgentToolRegistry | None = None,
        context_messages_provider: Callable[[ConversationSnapshot], list[ProviderMessage]] | None = None,
        usage_observability: LLMUsageObservability | None = None,
    ) -> None:
        self._runtime = ConversationRuntime(
            session_factory, llm_service, usage_observability or NullLLMUsageObservability()
        )
        self._titles = ThreadTitles(self._runtime)
        self._tool_registry = tool_registry or AgentToolRegistry()
        self._exchanges = SamplingExchanges(self._runtime, self._tool_registry)
        self._context_messages_provider = context_messages_provider
        self._claims: dict[int, SubmissionClaim] = {}
        self._claims_lock = threading.Lock()

    def has_thread_title_model(self) -> bool:
        return self._titles.has_thread_title_model()

    def generate_thread_title(self, thread_id: int) -> str:
        """Propose a new title without writing metadata."""
        return self._titles.generate_thread_title(thread_id)

    def auto_title_initial_thread(
        self,
        *,
        claim: SubmissionClaim,
        first_user_message_id: int,
        appended_snapshot: ConversationSnapshot | None = None,
    ) -> ConversationSnapshot | None:
        """Name the first accepted turn only while its thread is still untitled and active."""
        return self._titles.auto_title_initial_thread(
            claim=claim,
            first_user_message_id=first_user_message_id,
            appended_snapshot=appended_snapshot,
        )

    def is_initial_title_eligible(self, snapshot: ConversationSnapshot) -> bool:
        return self._titles.is_initial_title_eligible(snapshot)

    @property
    def tool_registry(self) -> AgentToolRegistry:
        return self._tool_registry

    def model_options(self) -> list[LLMModelOption]:
        return self._runtime.require_llm_service().model_options()

    def default_fq_model_key(self) -> str:
        return self._runtime.require_llm_service().default_fq_model_key()

    def validate_fq_model_key(self, fq_model_key: str) -> str:
        return self._runtime.require_llm_service().validate_fq_model_key(fq_model_key)

    def create_thread(self, input_data: CreateConversationThreadInput | None = None) -> ConversationSnapshot:
        input_data = input_data or CreateConversationThreadInput()
        title = input_data.title.strip() if input_data.title else None
        system_prompt = (input_data.system_prompt or "").strip() or default_agent_thread_system_prompt(
            input_data.interface_locale
        )
        model_key = (input_data.selected_fq_model_key or "").strip() or None
        now = _utc_now()
        row = ConversationThreadRow(
            title=title,
            project_id=input_data.project_id,
            system_prompt=system_prompt,
            selected_fq_model_key=model_key,
            created_at=now,
            updated_at=now,
        )
        with self._runtime.sessions() as session:
            if input_data.project_id is not None:
                self._require_workspace(session, input_data.project_id)
            self._runtime.repository.create_thread(session, row)
            session.commit()
        return ConversationSnapshot(thread=row, messages=[])

    @staticmethod
    def _require_workspace(session: Session, project_id: int) -> None:
        project = ProjectRepository().get(session, project_id)
        if project is None or not project.is_workspace:
            raise NotFoundError(f"Project '{project_id}' was not found.")

    def list_threads(self) -> list[ConversationThreadRow]:
        with self._runtime.sessions() as session:
            return self._runtime.repository.list_threads(session)

    def get_thread_snapshot(self, thread_id: int) -> ConversationSnapshot:
        return self._runtime.snapshot(thread_id)

    def usage_overviews(self, snapshot: ConversationSnapshot) -> tuple[ConversationUsageOverview, ...]:
        """Read safe token totals for completed User-to-LLM interactions."""

        return query_usage_overviews(snapshot, self._runtime.usage)

    def rename_thread(self, thread_id: int, title: str | None) -> ConversationSnapshot:
        with self._runtime.gate(thread_id):
            with self._runtime.sessions() as session:
                row = self._runtime.repository.rename_thread(
                    session, thread_id, title.strip() if title else None, _utc_now()
                )
                if row is None:
                    raise NotFoundError(f"Conversation Thread '{thread_id}' was not found.")
                session.commit()
            return self._runtime.snapshot(thread_id)

    def move_thread_to_project(self, thread_id: int, project_id: int | None) -> None:
        """只改变会话的项目归属，None 表示移出项目。提交或采样期间拒绝变更。"""
        with self._runtime.pending_lock, self._runtime.gate(thread_id), self._runtime.sessions() as session:
            thread = self._runtime.repository.get_thread(session, thread_id)
            if thread is None:
                raise NotFoundError(f"Conversation Thread '{thread_id}' was not found.")
            if thread.project_id == project_id:
                return
            with self._claims_lock:
                submitting = thread_id in self._claims
            if submitting or self._runtime.repository.list_pending(session, thread_id):
                raise ValidationError("Cannot move a conversation while a submission is active.")
            if project_id is not None:
                self._require_workspace(session, project_id)
            thread.project_id = project_id
            session.commit()

    def set_thread_model(self, thread_id: int, fq_model_key: str) -> ConversationSnapshot:
        selected = self.validate_fq_model_key(fq_model_key)
        with self._runtime.gate(thread_id):
            with self._runtime.sessions() as session:
                thread = self._runtime.repository.get_thread(session, thread_id)
                if thread is None:
                    raise NotFoundError(f"Conversation Thread '{thread_id}' was not found.")
                if self._runtime.repository.list_pending(session, thread_id):
                    raise ValidationError("Cannot change the model while LLM sampling is pending.")
                thread.selected_fq_model_key = selected
                thread.updated_at = _utc_now()
                session.add(thread)
                session.commit()
            return self._runtime.snapshot(thread_id)

    def delete_thread(self, thread_id: int) -> None:
        with self._runtime.pending_lock:
            with self._runtime.gate(thread_id):
                with self._runtime.sessions() as session:
                    if self._runtime.repository.list_pending(session, thread_id):
                        raise ValidationError("Cannot delete a Thread while LLM sampling is pending.")
                    with self._claims_lock:
                        if thread_id in self._claims:
                            raise ValidationError("Cannot delete a Thread while a submission is active.")
                    row = self._runtime.repository.delete_thread(session, thread_id)
                    if row is None:
                        raise NotFoundError(f"Conversation Thread '{thread_id}' was not found.")
                    session.commit()
                self._runtime.forget_thread_locked(thread_id)

    def pause_thread(self, thread_id: int) -> None:
        """Block new sends in this process until a new user message is appended. Never replay the paused frontier."""

        with self._runtime.pending_lock:
            with self._runtime.gate(thread_id):
                with self._runtime.sessions() as session:
                    if self._runtime.repository.get_thread(session, thread_id) is None:
                        raise NotFoundError(f"Conversation Thread '{thread_id}' was not found.")
                control = self._runtime.control_locked(thread_id)
                if not control.paused:
                    control.paused = True

    def is_thread_paused(self, thread_id: int) -> bool:
        """Return only runtime pause state; it is intentionally not durable."""

        with self._runtime.pending_lock:
            return self._runtime.control_locked(thread_id).paused

    def claim_user_submission(
        self,
        *,
        thread_id: int | None,
        client_submission_id: str,
        expected_frontier_id: int | None = None,
    ) -> SubmissionClaim:
        normalized_id = client_submission_id.strip()
        if not normalized_id:
            raise ValidationError("Client submission ID cannot be empty.")
        if thread_id is None:
            return SubmissionClaim(thread_id=None, expected_frontier_id=None, client_submission_id=normalized_id)
        with self._runtime.pending_lock:
            with self._runtime.gate(thread_id):
                snapshot = self._runtime.snapshot(thread_id)
                if expected_frontier_id is None and snapshot.messages:
                    expected_frontier_id = snapshot.messages[-1].id
                duplicate = next(
                    (message for message in snapshot.messages if message.client_submission_id == normalized_id),
                    None,
                )
                if duplicate is not None:
                    return SubmissionClaim(
                        thread_id=thread_id,
                        expected_frontier_id=expected_frontier_id,
                        client_submission_id=normalized_id,
                        existing_message_id=duplicate.id,
                    )
                validate_user_append_messages(
                    snapshot.messages,
                    expected_frontier_id,
                )
                claim = SubmissionClaim(
                    thread_id=thread_id,
                    expected_frontier_id=expected_frontier_id,
                    client_submission_id=normalized_id,
                    initial_title_eligible=self.is_initial_title_eligible(snapshot),
                )
                with self._claims_lock:
                    if thread_id in self._claims:
                        raise ValidationError("A submission is already active for this Thread.")
                    self._claims[thread_id] = claim
                return claim

    def release_user_submission_claim(self, claim: SubmissionClaim) -> None:
        if not claim.thread_id:
            return
        with self._claims_lock:
            if self._claims.get(claim.thread_id) is claim:
                self._claims.pop(claim.thread_id)

    def append_user_message(
        self,
        input_data: AppendUserMessageInput,
        *,
        expected_frontier_id: int | None = None,
        attachments: PreparedAttachments | None = None,
    ) -> ConversationSnapshot:
        """新消息与附件登记一起提交并解除暂停。重复提交只读快照，不登记附件。

        替换时在同一事务核对、截断和追加。确认失效时原历史和已登记的数据不变。
        """
        client_submission_id = input_data.client_submission_id.strip()
        if not client_submission_id:
            raise ValidationError("Client submission ID cannot be empty.")
        with self._runtime.pending_lock:
            with self._runtime.gate(input_data.thread_id):
                control = self._runtime.control_locked(input_data.thread_id)
                with self._runtime.sessions() as session:
                    thread = self._runtime.repository.get_thread(session, input_data.thread_id)
                    if thread is None:
                        raise NotFoundError(f"Conversation Thread '{input_data.thread_id}' was not found.")
                    messages = self._runtime.repository.list_messages(session, input_data.thread_id)
                    duplicate = next(
                        (row for row in messages if row.client_submission_id == client_submission_id),
                        None,
                    )
                    if duplicate is None:
                        validate_user_append_messages(
                            messages,
                            expected_frontier_id,
                        )
                        canonical_blocks = normalize_message_blocks(input_data.content_blocks)
                        if any(isinstance(block, SourceAttachmentBlock) for block in canonical_blocks):
                            raise ValidationError(
                                "SourceAttachmentBlock is a legacy presentation block and cannot be written to a new User Message."
                            )
                        sequence_index = len(messages)
                        if replacement := input_data.replacement:
                            edit = replacement.prepare(messages, canonical_blocks)
                            self._runtime.repository.delete_message_suffix(session, edit.removed)
                            sequence_index = edit.sequence_index
                            canonical_blocks = edit.content_blocks
                        row = ConversationMessageRow(
                            thread_id=input_data.thread_id,
                            sequence_index=sequence_index,
                            kind=ConversationMessageKind.USER,
                            client_submission_id=client_submission_id,
                            content_payload={"blocks": blocks_to_json(canonical_blocks)},
                            created_at=_utc_now(),
                        )
                        self._runtime.repository.append_message(session, row)
                        thread.updated_at = _utc_now()
                        session.add(thread)
                        with attachments.register_in(session) if attachments is not None else nullcontext():
                            session.commit()
                        # A new explicit User Message is the only re-entry
                        # command.  It never automatically replays the paused
                        # ToolResult frontier.
                        if control.paused:
                            control.paused = False
                    return ConversationSnapshot(
                        thread=thread,
                        messages=self._runtime.repository.list_messages(session, input_data.thread_id),
                    )

    def begin_sampling(
        self,
        *,
        thread_id: int,
        expected_frontier_id: int,
        tool_scope: ToolScope | None = None,
    ) -> PendingSampling:
        """Persist the pre-I/O placeholder and grant a live sampling capability."""

        return self._exchanges.begin(
            thread_id=thread_id,
            expected_frontier_id=expected_frontier_id,
            tool_scope=tool_scope or ToolScope(),
        )

    def sample_existing_frontier_stream(
        self,
        *,
        thread_id: int,
        expected_frontier_id: int,
        tool_scope: ToolScope | None = None,
        fq_model_key: str | None = None,
        provider: AgentProvider | None = None,
    ) -> Iterator[ConversationLiveEvent | PendingSampling]:
        """一次采样先通知占位消息，再报告重试或工具进度，最后交付整批待提交输出。

        交付前关闭流会撤销占位。调用方收到 PendingSampling 后须整批 settle_sampling 或 cancel_sampling。
        注入的同步提供方和运行时流式提供方共用同一准入及交付顺序。
        """
        effective_scope = tool_scope or ToolScope()
        pending = self.begin_sampling(
            thread_id=thread_id,
            expected_frontier_id=expected_frontier_id,
            tool_scope=effective_scope,
        )
        handed_off = False
        try:
            yield ConversationLiveEvent(kind="sampling_started", pending_message_id=pending.pending_message_id)
            snapshot = self._runtime.snapshot(thread_id)
            selected_model_key = fq_model_key or snapshot.thread.selected_fq_model_key
            messages = self._provider_messages(snapshot)
            tools = self._tool_registry.list_specs(effective_scope)
            final_response: ProviderResponse | None = None
            if provider is not None:
                self._exchanges.require_active(pending.pending_message_id)
                final_response = provider.complete(messages, tools)
            else:
                for event in self._runtime.require_llm_service().stream(
                    fq_model_key=selected_model_key,
                    messages=messages,
                    tools=tools,
                    before_provider_request=lambda: self._exchanges.require_active(pending.pending_message_id),
                ):
                    if isinstance(event, LLMRetryEvent):
                        yield ConversationLiveEvent(
                            kind="retry", pending_message_id=pending.pending_message_id, retry=event
                        )
                    elif isinstance(event, ProviderStreamEvent):
                        if event.is_tool_call_delta:
                            yield ConversationLiveEvent(
                                kind="tool_progress", pending_message_id=pending.pending_message_id
                            )
                        if event.response is not None:
                            final_response = event.response
            if final_response is None:
                raise ValidationError("LLM stream completed without a normalized response.")
            staged = self._exchanges.stage_response(
                pending.pending_message_id,
                final_response,
                fq_model_key=selected_model_key,
            )
            # Once the staged capability is delivered, the caller owns the
            # next explicit action: finalize it or cancel it.  Before that
            # handoff, generator abandonment must revoke the placeholder.
            handed_off = True
            yield staged
        finally:
            if not handed_off:
                self.cancel_sampling(pending.pending_message_id)

    def settle_sampling(
        self,
        pending_message_id: int,
        *,
        cancel_requested: Callable[[], bool] = lambda: False,
    ) -> ConversationSnapshot | None:
        """按模型给出的顺序执行整批工具，再一次提交助手输出和全部调用结果。

        首次调用前暂停会阻止执行。开始后暂停只阻止下一次采样，显式撤销则返回 None。
        单个工具失败作为该调用的结果提交，领域副作用不会随会话撤销而回滚。
        """
        return self._exchanges.settle_sampling(pending_message_id, cancel_requested=cancel_requested)

    def cancel_sampling(self, pending_message_id: int) -> None:
        """Revoke the pending exchange and remove its placeholder, if still current."""
        self._exchanges.cancel_sampling(pending_message_id)

    def discard_stale_pending_messages(self) -> int:
        """Main-writer startup barrier only. Workers must never call this."""
        return self._exchanges.discard_stale_pending_messages()

    def _provider_messages(self, snapshot: ConversationSnapshot) -> list[ProviderMessage]:
        return build_provider_messages(
            snapshot,
            tool_registry=self._tool_registry,
            context_messages_provider=self._context_messages_provider,
        )


__all__ = [
    "AppendUserMessageInput",
    "ConversationLiveEvent",
    "ConversationSnapshot",
    "ConversationUsageOverview",
    "CreateConversationThreadInput",
    "LLMConversationService",
    "PendingSampling",
    "SubmissionClaim",
    "ThreadPausedError",
]
