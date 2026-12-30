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
from collections.abc import Callable, Generator, Iterator

from sqlalchemy.orm import sessionmaker
from sqlmodel import Session

from ...exceptions import NotFoundError, ValidationError
from ...observability import (
    LLMTokenUsage,
    LLMUsageObservability,
    LLMUsageObservation,
    NullLLMUsageObservability,
)
from ..ai_providers import DEFAULT_CONTEXT_WINDOW
from ..storage.models import (
    ConversationCompactionRow,
    ConversationMessageKind,
    ConversationThreadRow,
    default_agent_thread_system_prompt,
)
from ..storage.repositories import ProjectRepository
from .compaction import (
    context_occupancy,
    is_context_length_error,
    plan_compaction,
    should_compact,
)
from .conversation_messages import build_provider_messages
from .conversation_models import (
    current_conversation_id,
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
from .providers import (
    AgentProvider,
    LLMRetryEvent,
    ProviderMessage,
    ProviderResponse,
    ProviderStreamEvent,
)
from .messages import AssistantOutputItem
from .sampling_exchanges import SamplingExchanges
from .service import LLMModelOption, LLMService
from .tool_protocol import (
    AgentToolSpec,
    ToolScope,
)
from .tool_registry import (
    AgentToolRegistry,
)
from .thread_order import arrange, is_pinned, order_key, rank_between, spaced_ranks
from .user_submissions import PreparedAttachments, UserSubmissions

LOGGER = logging.getLogger(__name__)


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
        self._submissions = UserSubmissions(self._runtime, self._titles)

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
            submitting = self._runtime.has_submission_locked(thread_id)
            if submitting or self._runtime.repository.list_pending(session, thread_id):
                raise ValidationError("Cannot move a conversation while a submission is active.")
            if project_id is not None:
                self._require_workspace(session, project_id)
            thread.project_id = project_id
            session.commit()

    def set_thread_pinned(self, thread_id: int, pinned: bool) -> None:
        """置顶只影响侧栏排列。新置顶的会话排在置顶区最上方，取消置顶后回到按创建时间排列。"""
        with self._runtime.gate(thread_id), self._runtime.sessions() as session:
            repository = self._runtime.repository
            thread = repository.get_thread(session, thread_id)
            if thread is None:
                raise NotFoundError(f"Conversation Thread '{thread_id}' was not found.")
            if is_pinned(thread) == pinned:
                return
            if pinned:
                ranks = [order_key(row) for row in repository.list_threads(session) if is_pinned(row)]
                thread.pinned_at = _utc_now()
                thread.display_rank = max(ranks) + 1.0 if ranks else None
            else:
                thread.pinned_at = None
                thread.display_rank = None
            session.commit()

    def reorder_thread(self, thread_id: int, *, above_id: int | None, below_id: int | None) -> None:
        """把会话放到侧栏同一段里两个相邻会话之间；只改排列，不改归属或置顶状态。"""
        with self._runtime.gate(thread_id), self._runtime.sessions() as session:
            repository = self._runtime.repository
            thread = repository.get_thread(session, thread_id)
            if thread is None:
                raise NotFoundError(f"Conversation Thread '{thread_id}' was not found.")
            if above_id is None and below_id is None:
                return
            neighbours = {key: repository.get_thread(session, key) for key in (above_id, below_id) if key is not None}
            if any(row is None for row in neighbours.values()):
                raise NotFoundError("A neighbouring conversation was not found.")

            def bounds() -> tuple[float | None, float | None]:
                above = order_key(neighbours[above_id]) if above_id is not None else None
                below = order_key(neighbours[below_id]) if below_id is not None else None
                return above, below

            rank = rank_between(*bounds())
            if rank is None:
                # Repeated drags into one gap exhaust float precision; respace the section and retry.
                section = [
                    row for row in arrange(repository.list_threads(session))
                    if row.id != thread_id and is_pinned(row) == is_pinned(thread)
                    and (is_pinned(row) or row.project_id == thread.project_id)
                ]
                if section:
                    for row, value in zip(section, spaced_ranks(section, order_key(section[0])), strict=True):
                        row.display_rank = value
                    session.flush()
                rank = rank_between(*bounds())
            if rank is not None:
                thread.display_rank = rank
            session.commit()

    def mark_thread_read(self, thread_id: int) -> None:
        with self._runtime.gate(thread_id), self._runtime.sessions() as session:
            thread = self._runtime.repository.get_thread(session, thread_id)
            if thread is not None and thread.unread:
                thread.unread = False
                session.commit()

    def record_turn_outcome(self, thread_id: int, *, failed: bool, unread: bool) -> None:
        """记录侧栏标记，不改动会话内容或时间。会话已删除时忽略；unread 只置位，由打开会话清除。"""
        with self._runtime.gate(thread_id), self._runtime.sessions() as session:
            thread = self._runtime.repository.get_thread(session, thread_id)
            if thread is None:
                return
            thread.last_turn_failed = failed
            thread.unread = thread.unread or unread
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
        """Reject deletion while either a submission or a sampling exchange owns this thread."""
        runtime = self._runtime
        with runtime.pending_lock, runtime.gate(thread_id):
            with runtime.sessions() as session:
                if runtime.repository.list_pending(session, thread_id):
                    raise ValidationError("Cannot delete a Thread while LLM sampling is pending.")
                if runtime.has_submission_locked(thread_id):
                    raise ValidationError("Cannot delete a Thread while a submission is active.")
                row = runtime.repository.delete_thread(session, thread_id)
                if row is None:
                    raise NotFoundError(f"Conversation Thread '{thread_id}' was not found.")
                session.commit()
            runtime.forget_thread_locked(thread_id)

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
        """准备附件前认领当前会话，已有提交直接返回原消息 ID，不占用认领。"""
        return self._submissions.claim(
            thread_id=thread_id, client_submission_id=client_submission_id, expected_frontier_id=expected_frontier_id,
        )

    def release_user_submission_claim(self, claim: SubmissionClaim) -> None:
        """结束本次认领。重复释放不会影响下一次提交。"""
        self._runtime.release_submission(claim)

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
        return self._submissions.append(input_data, expected_frontier_id=expected_frontier_id, attachments=attachments)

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
            tools = self._tool_registry.list_specs(effective_scope)
            with current_conversation_id.set(snapshot.usage_id):
                final_response = yield from self._sample_within_budget(
                    snapshot, tools, pending.pending_message_id, fq_model_key=selected_model_key, provider=provider
                )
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

    def _sample_within_budget(
        self,
        snapshot: ConversationSnapshot,
        tools: list[AgentToolSpec],
        pending_message_id: int,
        *,
        fq_model_key: str | None,
        provider: AgentProvider | None,
    ) -> Generator[ConversationLiveEvent, None, ProviderResponse]:
        """Summarise older history when the window is nearly full, or once after the provider rejects its length."""
        thread_id = snapshot.thread.id
        messages = self._provider_messages(snapshot)
        occupancy = context_occupancy(snapshot.messages, snapshot.compactions)
        if occupancy is not None and should_compact(occupancy, self._context_window(fq_model_key)) and (
            yield from self._compact(
                thread_id, pending_message_id, fq_model_key=fq_model_key, provider=provider,
                window=self._context_window(fq_model_key),
            )
        ):
            messages = self._provider_messages(self._runtime.snapshot(thread_id))
        try:
            return (yield from self._request_model(messages, tools, pending_message_id, fq_model_key, provider))
        except Exception as exc:
            if not is_context_length_error(exc) or not (
                yield from self._compact(
                    thread_id, pending_message_id, fq_model_key=fq_model_key, provider=provider,
                    window=self._context_window(fq_model_key), rejected=True,
                )
            ):
                raise
        messages = self._provider_messages(self._runtime.snapshot(thread_id))
        return (yield from self._request_model(messages, tools, pending_message_id, fq_model_key, provider))

    def _context_window(self, fq_model_key: str | None) -> int:
        llm = self._runtime.llm
        return DEFAULT_CONTEXT_WINDOW if llm is None else llm.context_window(fq_model_key)

    def _request_model(
        self,
        messages: list[ProviderMessage],
        tools: list[AgentToolSpec],
        pending_message_id: int,
        fq_model_key: str | None,
        provider: AgentProvider | None,
    ) -> Generator[ConversationLiveEvent, None, ProviderResponse]:
        if provider is not None:
            self._exchanges.require_active(pending_message_id)
            return provider.complete(messages, tools)
        events = self._runtime.require_llm_service().stream(
            fq_model_key=fq_model_key,
            messages=messages,
            tools=tools,
            before_provider_request=lambda: self._exchanges.require_active(pending_message_id),
        )
        return (yield from _forward_progress(events, pending_message_id))

    def _compact(
        self,
        thread_id: int,
        pending_message_id: int,
        *,
        fq_model_key: str | None,
        provider: AgentProvider | None,
        window: int,
        rejected: bool = False,
    ) -> Generator[ConversationLiveEvent, None, bool]:
        """Persist one new summary, made by the turn's own model. False leaves the history as it was."""
        snapshot = self._runtime.snapshot(thread_id)
        rows = [row for row in snapshot.messages if row.kind is not ConversationMessageKind.PENDING_LLM_SAMPLING]
        plan = plan_compaction(rows, snapshot.compactions, window=window, rejected=rejected)
        if plan is None:
            return False
        try:
            # The summary text is internal: only connection retries are reported, never its previews.
            request = self._request_model(plan.request, [], pending_message_id, fq_model_key, provider)
            while True:
                try:
                    event = next(request)
                except StopIteration as finished:
                    response = finished.value
                    break
                if event.kind == "retry":
                    yield event
            self._record_compaction_usage(thread_id, response, fq_model_key)
            summary = "\n".join(
                item.text or "" for item in response.output_items if isinstance(item, AssistantOutputItem)
            ).strip()
            if not summary or response.truncated:
                # Half a summary would silently lose history for good; the full history still works.
                LOGGER.warning("Conversation summary discarded: %s", "truncated" if summary else "empty")
                return False
        except ThreadPausedError:
            raise
        except Exception as exc:
            # A stopped exchange raises here; any other failure leaves the turn to try the full history.
            self._exchanges.require_active(pending_message_id)
            LOGGER.warning("Conversation summary failed: %s", exc.__class__.__name__)
            return False
        record = ConversationCompactionRow(
            thread_id=thread_id,
            first_kept_message_id=plan.first_kept_message_id,
            marker_message_id=plan.marker_message_id,
            summary=summary,
            created_at=_utc_now(),
        )
        with self._runtime.pending_lock, self._runtime.gate(thread_id):
            self._exchanges.require_active(pending_message_id)
            with self._runtime.sessions() as session:
                self._runtime.repository.add_compaction(session, record)
                session.commit()
        marker = next(row for row in rows if row.id == record.marker_message_id)
        yield ConversationLiveEvent(
            kind="compacted", pending_message_id=pending_message_id,
            compaction_id=record.id, sequence_index=marker.sequence_index,
        )
        return True

    def _record_compaction_usage(
        self, thread_id: int, response: ProviderResponse, fq_model_key: str | None
    ) -> None:
        usage = LLMTokenUsage.from_payload(response.usage_payload)
        if usage is not None:
            self._runtime.record_usage(LLMUsageObservation(
                operation="compaction", usage=usage, thread_id=thread_id, fq_model_key=fq_model_key,
            ))

    def _provider_messages(self, snapshot: ConversationSnapshot) -> list[ProviderMessage]:
        return build_provider_messages(
            snapshot,
            tool_registry=self._tool_registry,
            context_messages_provider=self._context_messages_provider,
        )


def _forward_progress(
    events: Iterator[ProviderStreamEvent | LLMRetryEvent],
    pending_message_id: int,
) -> Generator[ConversationLiveEvent, None, ProviderResponse]:
    """Only progress and display previews are observable before the final response is staged."""
    final_response: ProviderResponse | None = None
    for event in events:
        if isinstance(event, LLMRetryEvent):
            yield ConversationLiveEvent(kind="retry", pending_message_id=pending_message_id, retry=event)
            continue
        if event.answer_progress:
            yield ConversationLiveEvent(kind="answer_progress", pending_message_id=pending_message_id)
        if event.text_preview is not None:
            yield ConversationLiveEvent(
                kind="text_preview", pending_message_id=pending_message_id,
                text=event.text_preview, document=event.preview_document,
            )
        if event.is_tool_call_delta:
            yield ConversationLiveEvent(kind="tool_progress", pending_message_id=pending_message_id)
        if event.response is not None:
            final_response = event.response
    if final_response is None:
        raise ValidationError("LLM stream completed without a normalized response.")
    return final_response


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
