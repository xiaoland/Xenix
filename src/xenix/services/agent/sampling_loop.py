from __future__ import annotations

import threading
from collections.abc import Callable, Generator
from typing import Iterator

from ...exceptions import NotFoundError, ValidationError
from ..llm import (
    ConversationSnapshot,
    DatasetBlock,
    LLMConversationService,
    PendingSampling,
    ThreadPausedError,
    blocks_from_payload,
)
from ..llm.providers import AgentProvider
from ..llm.tool_protocol import ToolScope
from .chat_projection import ChatProjection
from .contracts import (
    LiveChatEvent,
    TurnSnapshot,
)


class SamplingLoop:
    """Continue past terminal tools until the assistant, pause or a steering message ends the turn."""

    def __init__(
        self,
        conversation_service: LLMConversationService,
        projection: ChatProjection,
        provider: AgentProvider | None,
        tool_name_scope_provider: Callable[[ConversationSnapshot], tuple[str, ...] | None] | None,
    ):
        self._conversation_service = conversation_service
        self._projection = projection
        self.provider = provider
        # The composition root may project a bounded advertised tool set from
        # finalized Conversation state (successful Tool activation calls).
        # Conversation freezes definitions per request; visibility does not
        # restrict execution of registered Tools.
        self._tool_name_scope_provider = tool_name_scope_provider
        self._cancel_events: dict[int, threading.Event] = {}
        # The local map is only a live callback aid.  No helper recurses
        # through this lock; the Conversation service remains the sole source
        # of truth for whether a pending Message exists.
        self._cancel_lock = threading.Lock()

    def cancel_sampling(self, pending_message_id: int) -> None:
        with self._cancel_lock:
            event = self._cancel_events.get(pending_message_id)
            if event is not None:
                event.set()
        self._conversation_service.cancel_sampling(pending_message_id)

    def run(
        self,
        thread_id: int,
        frontier_id: int,
        *,
        client_submission_id: str,
        should_steer: Callable[[], bool] | None = None,
    ) -> Iterator[LiveChatEvent | TurnSnapshot]:
        """每轮采样在同一处处理暂停、取消和流关闭，包括工具调用期间的中断。"""
        while True:
            # A Thread pause is a live admission barrier.  The current
            # exchange, if any, is allowed to settle; a paused loop must never
            # start another provider request merely because an old Tool Result
            # snapshot was already yielded.
            if self._conversation_service.is_thread_paused(thread_id) or (should_steer is not None and should_steer()):
                yield from self._settled_events(
                    thread_id,
                    pending_message_id=None,
                    client_submission_id=client_submission_id,
                )
                return
            following = yield from self._sample_once(thread_id, frontier_id, client_submission_id, should_steer)
            if following is None:
                return
            frontier_id = following

    def _sample_once(
        self,
        thread_id: int,
        frontier_id: int,
        client_submission_id: str,
        should_steer: Callable[[], bool] | None,
    ) -> Generator[LiveChatEvent | TurnSnapshot, None, int | None]:
        """Return the next tool-result frontier only after a successful exchange."""
        scope = self._sampling_tool_scope(thread_id)
        pending: PendingSampling | None = None
        active_pending_id: int | None = None
        try:
            for live in self._conversation_service.sample_existing_frontier_stream(
                thread_id=thread_id,
                expected_frontier_id=frontier_id,
                tool_scope=scope,
                provider=self.provider,
            ):
                if isinstance(live, PendingSampling):
                    pending = live
                    continue
                if live.kind == "sampling_started":
                    active_pending_id = live.pending_message_id
                    self._register_cancel_event(active_pending_id)
                yield from self._projection.live_event(
                    live,
                    thread_id=thread_id,
                    client_submission_id=client_submission_id,
                )
            if pending is None:
                raise ValidationError("LLM sampling did not complete its pending exchange.")

            pending_id = pending.pending_message_id
            snapshot = self._settle_proposal(pending, should_steer)
            self._clear_cancel_event(pending_id)
            active_pending_id = None
            if snapshot is None:
                yield from self._settled_events(
                    thread_id,
                    pending_message_id=pending_id,
                    client_submission_id=client_submission_id,
                )
                return None
            finished = pending.tool_count == 0 or self._conversation_service.is_thread_paused(thread_id)
            yield TurnSnapshot(
                pending_message_id=pending_id,
                client_submission_id=client_submission_id,
                snapshot=snapshot,
                chatbot_events=self._projection.events(snapshot, fresh_answer=finished and not pending.tool_count),
                is_final=finished,
            )
            return None if finished else snapshot.messages[-1].id
        except ThreadPausedError:
            yield from self._settled_events(
                thread_id,
                pending_message_id=active_pending_id,
                client_submission_id=client_submission_id,
            )
            return None
        except Exception:
            if active_pending_id is not None and self._cancel_requested(active_pending_id)():
                yield from self._settled_events(
                    thread_id,
                    active_pending_id,
                    client_submission_id=client_submission_id,
                )
                return None
            raise
        finally:
            if active_pending_id is not None:
                try:
                    # Closing a stream is semantically cancellation until a
                    # final snapshot has been committed.  Do not leave a
                    # durable placeholder merely because the UI stopped
                    # consuming its live events.
                    self._conversation_service.cancel_sampling(active_pending_id)
                finally:
                    self._clear_cancel_event(active_pending_id)

    def _settle_proposal(
        self, pending: PendingSampling, should_steer: Callable[[], bool] | None
    ) -> ConversationSnapshot | None:
        pending_id = pending.pending_message_id
        if pending.tool_count and should_steer is not None and should_steer():
            # No tool has started. A steering message may replace this proposal.
            self._conversation_service.cancel_sampling(pending_id)
            return None
        else:
            return self._conversation_service.settle_sampling(
                pending_id,
                cancel_requested=self._cancel_requested(pending_id),
            )

    def snapshot_if_thread_exists(self, thread_id: int) -> ConversationSnapshot | None:
        try:
            return self._conversation_service.get_thread_snapshot(thread_id)
        except NotFoundError:
            # Cancellation and Thread deletion may linearize before a late
            # provider/tool callback returns.  There is then no snapshot to
            # project; the stream still has a clean terminal outcome.
            return None

    def _settled_events(
        self,
        thread_id: int,
        pending_message_id: int | None,
        *,
        client_submission_id: str,
    ) -> Iterator[TurnSnapshot]:
        """Acknowledge pause or cancellation with the last canonical state.

        A Thread pause does not itself delete a pending exchange.  The
        Conversation service either already discarded a pre-admission
        placeholder or will let an admitted provider/Tool exchange settle.
        This projection is therefore only a UI terminal acknowledgement; it is
        never a durable Run/Turn or a synthetic Message.
        """

        snapshot = self.snapshot_if_thread_exists(thread_id)
        if pending_message_id is not None:
            self._clear_cancel_event(pending_message_id)
        if snapshot is None:
            return
        yield TurnSnapshot(
            pending_message_id=pending_message_id,
            client_submission_id=client_submission_id,
            snapshot=snapshot,
            chatbot_events=self._projection.events(snapshot),
            is_final=True,
        )

    def _sampling_tool_scope(self, thread_id: int) -> ToolScope:
        snapshot = self._conversation_service.get_thread_snapshot(thread_id)
        tool_names: tuple[str, ...] = ()
        if self._tool_name_scope_provider is not None:
            selected = self._tool_name_scope_provider(snapshot)
            if selected is not None:
                tool_names = self._normalize_tool_scope_names(selected)
        return ToolScope(
            tool_names=tool_names,
            dataset_ids=tuple(self._dataset_ids_from_snapshot(snapshot)),
        )

    @staticmethod
    def _normalize_tool_scope_names(names: tuple[str, ...]) -> tuple[str, ...]:
        normalized: list[str] = []
        for name in names:
            if not isinstance(name, str) or not name.strip():
                raise ValidationError("Tool scope names must be non-empty strings.")
            value = name.strip()
            if value not in normalized:
                normalized.append(value)
        return tuple(normalized)

    @staticmethod
    def _dataset_ids_from_snapshot(snapshot: ConversationSnapshot) -> list[int]:
        found: list[int] = []
        for message in snapshot.messages:
            for block in blocks_from_payload(message.content_payload):
                if isinstance(block, DatasetBlock) and block.dataset_id not in found:
                    found.append(block.dataset_id)
        return found

    def _register_cancel_event(self, pending_message_id: int) -> None:
        with self._cancel_lock:
            self._cancel_events.setdefault(pending_message_id, threading.Event())

    def _clear_cancel_event(self, pending_message_id: int) -> None:
        with self._cancel_lock:
            self._cancel_events.pop(pending_message_id, None)

    def _cancel_requested(self, pending_message_id: int) -> Callable[[], bool]:
        with self._cancel_lock:
            event = self._cancel_events.get(pending_message_id)

        def requested() -> bool:
            return event.is_set() if event is not None else False

        return requested
