from __future__ import annotations

from dataclasses import replace
from functools import partial
from typing import Any, Iterator

from ...exceptions import NotFoundError, report_exception
from ..dataset_contracts import DatasetSourcePresentation
from ..dataset_service import DatasetService
from ..llm import (
    ConversationLiveEvent,
    ConversationSnapshot,
    ConversationUsageOverview,
    DatasetBlock,
    LLMConversationService,
    TextBlock,
    blocks_from_payload,
)
from ..llm.messages import MarkdownBlock
from ..llm.providers import LLMRetryEvent
from ..storage.models import ConversationMessageKind
from .. import answer_ui
from .chatbot_events import (
    ChatbotEvent,
    ChatbotEventAuthor,
    ChatbotEventKind,
    ChatbotEventStatus,
    build_activity_chatbot_event,
    build_compaction_chatbot_event,
    build_llm_connection_chatbot_event,
    build_thinking_chatbot_event,
    enrich_chatbot_events_with_source_attachments,
    project_chatbot_events,
)
from .contracts import (
    LiveChatEvent,
    MessageDraft,
    MessageDraftAttachment,
)
from .tool_presentations import tool_presentation_for_name


class ChatProjection:
    """Derive editable drafts, messages and progress from canonical and live events."""

    def __init__(self, conversations: LLMConversationService, datasets: DatasetService | None) -> None:
        self._conversation_service = conversations
        self._dataset_service = datasets

    def message_draft(self, thread_id: int, message_id: int) -> MessageDraft:
        snapshot = self._conversation_service.get_thread_snapshot(thread_id)
        match = next(
            (
                (index, row)
                for index, row in enumerate(snapshot.messages)
                if row.id == message_id
                and row.kind in {ConversationMessageKind.USER, ConversationMessageKind.ASSISTANT}
            ),
            None,
        )
        if match is None:
            raise NotFoundError("The message is no longer available.")
        index, message = match
        blocks = blocks_from_payload(message.content_payload)
        text = (
            "\n\n".join(block.text for block in blocks if isinstance(block, (TextBlock, MarkdownBlock)))
            or message.text
            or ""
        )
        if message.kind is ConversationMessageKind.ASSISTANT:
            text = answer_ui.visible_text(text, snapshot.thread.system_prompt)
        groups: dict[tuple[str, int], tuple[str, str | None, list[int]]] = {}
        for block in blocks:
            if isinstance(block, DatasetBlock):
                source = self._resolve_dataset_source_presentation(block.dataset_id)
                key = ("source", source.source_group_id) if source is not None else ("dataset", block.dataset_id)
                if key not in groups:
                    groups[key] = (
                        source.file_name if source is not None else block.name or str(block.dataset_id),
                        (source.original_path or source.open_path) if source is not None else None,
                        [],
                    )
                groups[key][2].append(block.dataset_id)
        return MessageDraft(
            text=text,
            following_ids=tuple(
                row.id
                for row in snapshot.messages[index + 1 :]
                if row.kind is not ConversationMessageKind.PENDING_LLM_SAMPLING
            ),
            attachments=tuple(MessageDraftAttachment(name, path, tuple(ids)) for name, path, ids in groups.values()),
        )

    def events(self, snapshot: ConversationSnapshot, *, fresh_answer: bool = False) -> list[ChatbotEvent]:
        canonical_events = project_chatbot_events(snapshot, tool_presentation_lookup=tool_presentation_for_name)
        if answer_ui.interactive_prompt(snapshot.thread.system_prompt):
            self._project_answers(canonical_events, fresh_answer=fresh_answer, system_prompt=snapshot.thread.system_prompt)
        canonical_events = enrich_chatbot_events_with_source_attachments(
            snapshot,
            canonical_events,
            self._resolve_dataset_source_presentation,
        )
        canonical_events = self._enrich_dataset_audits(canonical_events)
        usage_by_terminal = {
            overview.terminal_llm_message_id: _usage_chatbot_event(overview)
            for overview in self._conversation_service.usage_overviews(snapshot)
        }
        events: list[ChatbotEvent] = []
        for event in canonical_events:
            events.append(event)
            usage_event = usage_by_terminal.pop(int(event.id), None) if event.id.isdecimal() else None
            if usage_event is not None:
                events.append(usage_event)
        return events

    def _project_answers(
        self, events: list[ChatbotEvent], *, fresh_answer: bool, system_prompt: str = answer_ui.MARKER,
    ) -> None:
        attachments: dict[int, int | None] = {}
        enabled = answer_ui.enabled()
        for event in events:
            if event.author is ChatbotEventAuthor.USER:
                attachments = {
                    block["dataset_id"]: block.get("row_count")
                    for block in event.content_blocks if block["type"] == "dataset"
                }
            if event.kind is not ChatbotEventKind.TEXT or event.author is not ChatbotEventAuthor.ASSISTANT or not event.text:
                continue
            answer = answer_ui.parse_answer(event.text, system_prompt)
            if answer is None:
                continue
            if not enabled or not answer.source:
                event.interactive_answer = replace(answer, source="", disabled=not enabled)
                continue
            if answer.dataset_id is not None:
                count = attachments.get(answer.dataset_id)
                if count is None or count > 25 or self._dataset_service is None:
                    event.interactive_answer = replace(answer, source="")
                    continue
                answer = replace(
                    answer, row_count=count, load_rows=partial(self._answer_rows, answer.dataset_id, count),
                )
            event.interactive_answer = replace(answer, auto_start=fresh_answer and event is events[-1])

    def _answer_rows(self, dataset_id: int, count: int) -> str | None:
        """Read only the authorized attachment, and only when this answer is opened."""
        assert self._dataset_service is not None
        try:
            frame = self._dataset_service.preview_dataset(dataset_id)
            if frame.height == count and frame.estimated_size() <= 32768:
                rows = frame.write_json()
                if len(rows.encode()) <= 32768:
                    return rows
        except Exception as exc:
            report_exception(exc)
        return None

    def _enrich_dataset_audits(
        self,
        events: list[ChatbotEvent],
    ) -> list[ChatbotEvent]:
        if self._dataset_service is None:
            return events
        enriched: list[ChatbotEvent] = []
        for event in events:
            if event.kind is not ChatbotEventKind.TOOL or not event.tool_call_id:
                enriched.append(event)
                continue
            audits = self._dataset_service.resolve_dataset_audits_for_tool_call(event.tool_call_id)
            if not audits:
                enriched.append(event)
                continue
            detail_blocks = [*event.detail_blocks]
            detail_blocks.extend(
                {
                    "type": "dataset_audit",
                    **audit.model_dump(mode="json"),
                }
                for audit in audits
            )
            enriched.append(event.model_copy(update={"detail_blocks": detail_blocks}))
        return enriched

    @staticmethod
    def _thinking_event(
        thread_id: int,
        pending_message_id: int,
        *,
        client_submission_id: str,
    ) -> LiveChatEvent:
        return LiveChatEvent(
            kind="thinking",
            thread_id=thread_id,
            pending_message_id=pending_message_id,
            client_submission_id=client_submission_id,
            chatbot_event=build_thinking_chatbot_event(
                pending_message_id=pending_message_id,
                status=ChatbotEventStatus.IN_PROGRESS,
            ),
        )

    def live_event(
        self,
        event: ConversationLiveEvent,
        *,
        thread_id: int,
        client_submission_id: str,
    ) -> Iterator[LiveChatEvent]:
        if event.kind == "sampling_started":
            yield self._thinking_event(
                thread_id,
                event.pending_message_id,
                client_submission_id=client_submission_id,
            )
        elif event.kind == "compacted" and event.compaction_id is not None:
            yield LiveChatEvent(
                kind="notice",
                thread_id=thread_id,
                pending_message_id=event.pending_message_id,
                client_submission_id=client_submission_id,
                chatbot_event=build_compaction_chatbot_event(
                    compaction_id=event.compaction_id, sequence_index=event.sequence_index
                ),
            )
            # Placing the note withdraws the working indicator; the turn is still running.
            yield self._thinking_event(
                thread_id, event.pending_message_id, client_submission_id=client_submission_id
            )
        elif event.kind == "retry" and event.retry is not None:
            yield LiveChatEvent(
                kind="connection",
                thread_id=thread_id,
                pending_message_id=event.pending_message_id,
                client_submission_id=client_submission_id,
                chatbot_event=build_llm_connection_chatbot_event(
                    sampling_id=event.pending_message_id,
                    retry_events=[_retry_payload(event.retry)],
                ),
            )
        elif event.kind in {"tool_progress", "answer_progress", "text_preview"}:
            activity = build_activity_chatbot_event(pending_message_id=event.pending_message_id, sequence_index=0)
            if event.kind == "answer_progress":
                activity.summary = "interactive_answer"
            elif event.kind == "text_preview":
                # Text being written; the next snapshot replaces it.
                activity.summary = "answer_preview_document" if event.document else "answer_preview"
                activity.text = event.text
            yield LiveChatEvent(
                kind="activity",
                thread_id=thread_id,
                pending_message_id=event.pending_message_id,
                client_submission_id=client_submission_id,
                chatbot_event=activity,
            )

    def _resolve_dataset_source_presentation(self, dataset_id: int) -> DatasetSourcePresentation | None:
        """Read presentation metadata without allowing it to affect replay."""

        if self._dataset_service is None:
            return None
        try:
            return self._dataset_service.resolve_dataset_source_presentation(dataset_id)
        except Exception as exc:
            report_exception(exc)
            return None


def _usage_chatbot_event(overview: ConversationUsageOverview) -> ChatbotEvent:
    return ChatbotEvent(
        id=f"{overview.terminal_llm_message_id}:usage",
        kind=ChatbotEventKind.USAGE,
        sequence_index=overview.terminal_sequence_index,
        author=ChatbotEventAuthor.ASSISTANT,
        status=ChatbotEventStatus.COMPLETED,
        source_message_ids=[overview.root_user_message_id, overview.terminal_llm_message_id],
        usage_payload=overview.usage.to_payload(),
    )


def _retry_payload(retry: LLMRetryEvent) -> dict[str, Any]:
    return retry.to_payload()
