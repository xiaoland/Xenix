from __future__ import annotations

import copy
import logging
from collections.abc import Callable
from typing import Any

from sqlmodel import select

from ...exceptions import NotFoundError, ValidationError
from ...observability import (
    LLMTokenUsage,
    LLMUsageObservation,
)
from ..storage.identity import reserve_ids
from ..storage.models import (
    ConversationMessageKind,
    ConversationMessageRow,
)
from .conversation_messages import (
    build_final_message_rows,
    validate_exchange_result_budget,
)
from .conversation_models import (
    ConversationSnapshot,
    PendingSampling,
    ThreadPausedError,
    _PendingExchange,
    _utc_now,
)
from .conversation_runtime import ConversationRuntime
from .conversation_usage import primary_usage_root
from .messages import (
    AssistantOutputItem,
    ProviderOutputItem,
    ToolCallOutputItem,
)
from .providers import (
    ProviderResponse,
)
from .tool_protocol import (
    StagedToolCall,
    ToolExecutionContext,
    ToolScope,
    scope_fingerprint,
    terminal_tool_result,
    tool_failure_from_exception,
)
from .tool_registry import (
    AgentToolRegistry,
)


class SamplingExchanges:
    """Own a placeholder from admission to one atomic commit or explicit revocation.

    The caller does provider I/O. Only this owner may stage output, invoke its
    tools, and replace a pending message with the complete terminal exchange.
    """

    def __init__(self, runtime: ConversationRuntime, tools: AgentToolRegistry) -> None:
        self._runtime = runtime
        self._tool_registry = tools
        self._pending: dict[int, _PendingExchange] = {}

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
        with self._runtime.pending_lock:
            exchange = self._pending.get(pending_message_id)
            if exchange is None or exchange.cancelled:
                return None
            if not exchange.output_items or exchange.tool_execution_started:
                raise ValidationError("Sampling is not ready to settle.")
            with self._runtime.gate(exchange.thread_id):
                if self._exchange_is_paused_locked(exchange):
                    self._discard_pending_locked(exchange.thread_id, expected_pending_id=pending_message_id)
                    raise ThreadPausedError(exchange.thread_id)
                exchange.tool_execution_started = bool(exchange.calls)

        for call_id, call in exchange.calls.items():
            if cancel_requested() or exchange.cancelled:
                self.cancel_sampling(pending_message_id)
                return None
            try:
                outcome = self._tool_registry.invoke(
                    tool_name=call.tool_name,
                    arguments=call.arguments,
                    context=ToolExecutionContext(
                        thread_id=exchange.thread_id,
                        tool_call_message_id=call_id,
                        dataset_ids=exchange.scope.dataset_ids,
                        cancel_requested=cancel_requested,
                    ),
                )
                terminal = terminal_tool_result(outcome)
            except Exception as exc:
                logging.getLogger(__name__).exception("Operation failed: %s", exc)
                terminal = terminal_tool_result(tool_failure_from_exception(exc))

            with self._runtime.pending_lock:
                if exchange.cancelled or cancel_requested():
                    self.cancel_sampling(pending_message_id)
                    return None
                exchange.results[call_id] = terminal
        return self._finalize_exchange(pending_message_id)

    def cancel_sampling(self, pending_message_id: int) -> None:
        with self._runtime.pending_lock:
            exchange = self._pending.get(pending_message_id)
            if exchange is None:
                return
            with self._runtime.gate(exchange.thread_id):
                self._discard_pending_locked(exchange.thread_id, expected_pending_id=pending_message_id)

    def discard_stale_pending_messages(self) -> int:
        """Main-writer startup barrier only; workers must never call this."""

        removed = 0
        with self._runtime.sessions() as session:
            stale = session.exec(
                select(ConversationMessageRow).where(
                    ConversationMessageRow.kind == ConversationMessageKind.PENDING_LLM_SAMPLING
                )
            ).all()
            for row in stale:
                session.delete(row)
                removed += 1
            session.commit()
        with self._runtime.pending_lock:
            self._pending.clear()
        return removed

    def begin(
        self,
        *,
        thread_id: int,
        expected_frontier_id: int,
        tool_scope: ToolScope,
    ) -> PendingSampling:
        # Tool definitions are part of the pre-I/O sampling capability.  Fully
        # validate their fingerprint before durable state changes so an invalid
        # registry cannot leave a placeholder tombstone behind.
        advertised_scope_fingerprint = scope_fingerprint(tool_scope, self._tool_registry.list_specs(tool_scope))
        # Every path that both observes and mutates a pending capability takes
        # the locks in this order.  It prevents a begin/cancel inversion while
        # keeping provider and tool I/O outside both locks.
        with self._runtime.pending_lock:
            with self._runtime.gate(thread_id):
                control = self._runtime.control_locked(thread_id)
                if control.paused:
                    raise ThreadPausedError(thread_id)
                with self._runtime.sessions() as session:
                    thread = self._runtime.repository.get_thread(session, thread_id)
                    if thread is None:
                        raise NotFoundError(f"Conversation Thread '{thread_id}' was not found.")
                    messages = self._runtime.repository.list_messages(session, thread_id)
                    if any(row.kind is ConversationMessageKind.PENDING_LLM_SAMPLING for row in messages):
                        raise ValidationError("LLM sampling is already pending for this Thread.")
                    if not messages or messages[-1].id != expected_frontier_id:
                        raise ValidationError("The requested LLM frontier is stale.")
                    if messages[-1].kind not in {
                        ConversationMessageKind.USER,
                        ConversationMessageKind.CLIENT_CONTROL,
                        ConversationMessageKind.TOOL_RESULT,
                    }:
                        raise ValidationError("The Thread frontier is not eligible for LLM sampling.")
                    row = ConversationMessageRow(
                        thread_id=thread_id,
                        sequence_index=len(messages),
                        kind=ConversationMessageKind.PENDING_LLM_SAMPLING,
                        created_at=_utc_now(),
                    )
                    self._runtime.repository.append_message(session, row)
                    session.commit()
                exchange = _PendingExchange(
                    pending_message_id=row.id,
                    thread_id=thread_id,
                    sequence_index=row.sequence_index,
                    frontier_message_id=expected_frontier_id,
                    root_user_message_id=primary_usage_root(messages),
                    scope=tool_scope,
                    scope_fingerprint=advertised_scope_fingerprint,
                )
                self._pending[row.id] = exchange
                return PendingSampling(
                    pending_message_id=row.id,
                    thread_id=thread_id,
                )

    def stage_response(
        self,
        pending_message_id: int,
        response: ProviderResponse,
        *,
        fq_model_key: str | None,
    ) -> PendingSampling:
        observation = self._primary_usage_observation(
            pending_message_id=pending_message_id,
            usage_payload=response.usage_payload,
            fq_model_key=fq_model_key,
        )
        if observation is not None:
            # The provider has already spent these tokens even if later
            # canonical-output validation rejects the response.  The journal
            # preserves that fact; only a closed canonical interaction makes
            # it eligible for a Chatbot overview.
            self._runtime.record_usage(observation)
        self.require_active(pending_message_id)
        pending = self._stage_provider_output(pending_message_id, response.output_items)
        usage = observation.usage if observation is not None else None
        if usage is not None and usage.input_tokens:
            with self._runtime.pending_lock:
                self._current_exchange(pending_message_id).context_tokens = usage.input_tokens + usage.output_tokens
        return pending

    def _stage_provider_output(
        self,
        pending_message_id: int,
        output_items: list[ProviderOutputItem],
    ) -> PendingSampling:
        if not output_items:
            raise ValidationError("LLM output is empty.")
        with self._runtime.pending_lock:
            exchange = self._current_exchange(pending_message_id)
            calls: dict[int, StagedToolCall] = {}
            assistant_seen = False
            for item in output_items:
                if isinstance(item, AssistantOutputItem):
                    if assistant_seen or item.is_empty:
                        raise ValidationError("LLM Assistant output is malformed.")
                    assistant_seen = True
                    continue
                if not isinstance(item, ToolCallOutputItem):
                    raise ValidationError("LLM output item is unsupported.")
                # Resolve against all registrations, independently of advertised
                # definitions. Unknown names survive to invocation as ToolFailures.
                requested_name = item.provider_name or item.tool_name
                call_id = reserve_ids(self._runtime.sessions)[0]
                calls[call_id] = StagedToolCall(
                    pending_message_id=pending_message_id,
                    staged_call_id=call_id,
                    provider_call_id=item.provider_call_id,
                    tool_name=self._tool_registry.resolve_name(requested_name),
                    provider_name=requested_name,
                    arguments=copy.deepcopy(item.arguments),
                    scope_fingerprint=exchange.scope_fingerprint,
                )
            exchange.output_items = tuple(output_items)
            exchange.calls = calls
            return PendingSampling(
                pending_message_id=pending_message_id,
                thread_id=exchange.thread_id,
                tool_count=len(calls),
                has_assistant_output=assistant_seen,
            )

    def _finalize_exchange(self, pending_message_id: int) -> ConversationSnapshot:
        with self._runtime.pending_lock:
            exchange = self._current_exchange(pending_message_id)
            if exchange.calls and len(exchange.calls) != len(exchange.results):
                raise ValidationError("The complete terminal Tool Result set is required before finalization.")
        try:
            with self._runtime.pending_lock:
                exchange = self._current_exchange(pending_message_id)
                validate_exchange_result_budget(exchange)
                with self._runtime.gate(exchange.thread_id):
                    if not exchange.tool_execution_started and self._exchange_is_paused_locked(exchange):
                        self._discard_pending_locked(exchange.thread_id, expected_pending_id=pending_message_id)
                        raise ThreadPausedError(exchange.thread_id)
                    with self._runtime.sessions() as session:
                        pending = self._runtime.repository.get_message(session, pending_message_id)
                        if pending is None or pending.kind is not ConversationMessageKind.PENDING_LLM_SAMPLING:
                            raise ValidationError("The pending LLM exchange is no longer current.")
                        if pending.thread_id != exchange.thread_id:
                            raise ValidationError("The pending LLM exchange has an invalid Thread.")
                        session.delete(pending)
                        # The final Message reuses the placeholder's sequence slot.
                        # SQLite unique checks run per statement, so force the delete
                        # before staging its immutable replacements.
                        session.flush()
                        sequence = exchange.sequence_index
                        inserted = build_final_message_rows(exchange, sequence)
                        for row in inserted:
                            if row.kind in (ConversationMessageKind.ASSISTANT, ConversationMessageKind.TOOL_CALL):
                                row.context_tokens = exchange.context_tokens
                            session.add(row)
                        thread = self._runtime.repository.get_thread(session, exchange.thread_id)
                        if thread is None:
                            raise NotFoundError(f"Conversation Thread '{exchange.thread_id}' was not found.")
                        thread.updated_at = _utc_now()
                        session.add(thread)
                        session.commit()
                        snapshot = self._runtime.read_snapshot(session, exchange.thread_id)
                    self._pending.pop(pending_message_id, None)
                    return snapshot
        except Exception:
            # Any failure after the exchange passed its public preconditions
            # must leave neither a durable placeholder nor an in-memory writer
            # capability.  Canonical state therefore returns to its client
            # frontier rather than retaining a recoverable pseudo-run.
            self.cancel_sampling(pending_message_id)
            raise

    def _primary_usage_observation(
        self,
        *,
        pending_message_id: int,
        usage_payload: dict[str, Any] | None,
        fq_model_key: str | None,
    ) -> LLMUsageObservation | None:
        usage = LLMTokenUsage.from_payload(usage_payload)
        if usage is None:
            return None
        with self._runtime.pending_lock:
            exchange = self._pending.get(pending_message_id)
            if exchange is None:
                return None
            return LLMUsageObservation(
                operation="primary",
                usage=usage,
                thread_id=exchange.thread_id,
                root_user_message_id=exchange.root_user_message_id,
                frontier_message_id=exchange.frontier_message_id,
                pending_message_id=exchange.pending_message_id,
                fq_model_key=fq_model_key,
            )

    def require_active(self, pending_message_id: int) -> None:
        """Check both provider admission and response delivery against runtime pause."""

        with self._runtime.pending_lock:
            exchange = self._current_exchange(pending_message_id)
            with self._runtime.gate(exchange.thread_id):
                if self._exchange_is_paused_locked(exchange):
                    self._discard_pending_locked(exchange.thread_id, expected_pending_id=pending_message_id)
                    raise ThreadPausedError(exchange.thread_id)

    def _exchange_is_paused_locked(self, exchange: _PendingExchange) -> bool:
        return self._runtime.control_locked(exchange.thread_id).paused

    def _discard_pending_locked(self, thread_id: int, expected_pending_id: int | None) -> None:
        matching_ids = {
            pending_id
            for pending_id, exchange in self._pending.items()
            if exchange.thread_id == thread_id and (expected_pending_id is None or pending_id == expected_pending_id)
        }
        committed = False
        try:
            with self._runtime.sessions() as session:
                pending_rows = self._runtime.repository.list_pending(session, thread_id)
                for row in pending_rows:
                    if expected_pending_id is not None and row.id != expected_pending_id:
                        continue
                    matching_ids.add(row.id)
                    session.delete(row)
                session.commit()
                committed = True
        finally:
            if committed:
                # A finalization can commit before reading the final snapshot
                # fails; there is then no DB placeholder left to discover, but
                # the memory capability must still be revoked exactly once.
                # Conversely, a failed deletion transaction retains the live
                # capability so the caller sees the database failure instead
                # of being left with an unreachable durable placeholder.
                for pending_id in matching_ids:
                    exchange = self._pending.pop(pending_id, None)
                    if exchange is not None:
                        exchange.cancelled = True

    def _current_exchange(self, pending_message_id: int) -> _PendingExchange:
        exchange = self._pending.get(pending_message_id)
        if exchange is None or exchange.cancelled:
            raise ValidationError("The pending LLM exchange is no longer current.")
        return exchange
