"""Conversation data models shared by the LLM conversation boundary.

These typed values cross the Conversation boundary: inputs, snapshots,
submission claims, live events, and the process-local control/exchange types.
They are independent of the service so ``LLMConversationService`` can stay a
narrow canonical writer.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import NAMESPACE_URL, uuid5

from pydantic import field_validator
from sqlmodel import Field, SQLModel

from ...exceptions import NotFoundError, ValidationError
from ...observability import LLMUsageAggregate
from ..storage.models import (
    ConversationCompactionRow,
    ConversationMessageKind,
    ConversationMessageRow,
    ConversationThreadRow,
    ConversationToolResultStatus,
)
from .messages import (
    CanonicalMessageBlock,
    DatasetBlock,
    ProviderOutputItem,
    blocks_from_payload,
    normalize_message_blocks,
)
from .providers import LLMRetryEvent
from .tool_protocol import (
    StagedToolCall,
    TerminalToolResult,
    ToolScope,
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class CreateConversationThreadInput(SQLModel):
    title: str | None = None
    project_id: int | None = None
    system_prompt: str | None = None
    interface_locale: str | None = None
    selected_fq_model_key: str | None = None


@dataclass(frozen=True)
class ConfirmedEdit:
    """仅在当前会话写事务内有效。删除目标及其后所有消息，在原位置插入一条新用户消息。"""

    sequence_index: int
    removed: list[ConversationMessageRow]
    content_blocks: tuple[CanonicalMessageBlock, ...]


class UserMessageReplacement(SQLModel):
    """以新消息替换一条用户消息并截断其后的历史，数据集、成果和任务独立保留。

    confirmed_following_ids 必须按顺序列出目标之后的所有已提交记录，包含工具调用和结果。
    retained_dataset_ids 为 None 时保留全部原数据附件，空元组表示全部移除，指定编号按原顺序保留。
    """

    message_id: int
    confirmed_following_ids: tuple[int, ...] = ()
    retained_dataset_ids: tuple[int, ...] | None = None

    def prepare(
        self, messages: list[ConversationMessageRow], new_blocks: tuple[CanonicalMessageBlock, ...],
    ) -> ConfirmedEdit:
        """写入前核对最新历史。目标消失时抛 NotFoundError，确认过期时以 conversation_edit_changed 拒绝。"""
        for index, target in enumerate(messages):
            if target.id == self.message_id and target.kind is ConversationMessageKind.USER:
                removed = messages[index:]
                break
        else:
            raise NotFoundError("The user message to edit was not found.")
        if tuple(row.id for row in removed[1:]) != self.confirmed_following_ids:
            raise ValidationError(
                "The messages following this edit have changed.", error_code="conversation_edit_changed",
            )
        retained = tuple(
            block for block in blocks_from_payload(target.content_payload)
            if isinstance(block, DatasetBlock)
            and (self.retained_dataset_ids is None or block.dataset_id in self.retained_dataset_ids)
        )
        if not new_blocks and not retained:
            raise ValidationError("A conversation message needs text or at least one attachment.")
        return ConfirmedEdit(index, removed, new_blocks + retained)


class AppendUserMessageInput(SQLModel):
    thread_id: int
    client_submission_id: str
    content_blocks: list[CanonicalMessageBlock] = Field(default_factory=list)
    replacement: UserMessageReplacement | None = None

    @field_validator("content_blocks", mode="before")
    @classmethod
    def _parse_content_blocks(cls, value: Any) -> list[CanonicalMessageBlock]:
        return list(normalize_message_blocks(value))


current_conversation_id: ContextVar[str | None] = ContextVar("current_conversation_id", default=None)


class ConversationSnapshot(SQLModel):
    thread: ConversationThreadRow
    messages: list[ConversationMessageRow] = Field(default_factory=list)
    # Oldest first. They change what providers receive, never what the user reads.
    compactions: list[ConversationCompactionRow] = Field(default_factory=list)

    @property
    def usage_id(self) -> str:
        # Local row numbers can repeat across installations. SQLite returns naive UTC on reload.
        created = self.thread.created_at
        if created.tzinfo is not None:
            created = created.astimezone(timezone.utc).replace(tzinfo=None)
        return str(uuid5(NAMESPACE_URL, f"xenix:conversation:{self.thread.id}:{created.isoformat()}"))

    def successful_tool_arguments(self, tool_id: str) -> Iterator[dict[str, Any]]:
        """按调用身份匹配成功结果。即使结果分页，原调用仍保留已通过校验的参数。"""
        succeeded = {
            row.tool_call_message_id for row in self.messages
            if row.result_status is ConversationToolResultStatus.SUCCEEDED
        }
        for row in self.messages:
            if row.tool_id == tool_id and row.id in succeeded and row.arguments_payload is not None:
                yield row.arguments_payload


@dataclass(frozen=True)
class ConversationUsageOverview:
    """A read-only usage projection for one completed User interaction."""

    root_user_message_id: int
    terminal_llm_message_id: int
    terminal_sequence_index: int
    usage: LLMUsageAggregate


@dataclass(frozen=True)
class SubmissionClaim:
    """认领期间同一会话只接纳一次追加。existing_message_id 表示原提交已经落库。"""

    thread_id: int | None
    expected_frontier_id: int | None
    client_submission_id: str
    initial_title_eligible: bool = False
    existing_message_id: int | None = None


@dataclass(frozen=True)
class PendingSampling:
    """只有同批工具结果齐备后才能提交快照。pending_message_id 在提交或取消后失效。"""

    pending_message_id: int
    thread_id: int
    tool_count: int = 0
    has_assistant_output: bool = False


@dataclass(frozen=True)
class ConversationLiveEvent:
    kind: Literal["sampling_started", "retry", "tool_progress", "answer_progress", "text_preview", "compacted"]
    pending_message_id: int
    retry: LLMRetryEvent | None = None
    staged_call_id: int | None = None
    text: str = ""
    document: bool = False
    compaction_id: int | None = None
    sequence_index: int = 0


class ThreadPausedError(ValidationError):
    """A runtime-only Thread pause prevented a new LLM provider request."""

    def __init__(self, thread_id: int) -> None:
        super().__init__(
            f"LLM sampling is paused for Thread '{thread_id}'.",
            error_code="llm_thread_paused",
        )


@dataclass
class _ThreadControl:
    """Pause and admission for one thread, protected by ConversationRuntime.pending_lock."""

    paused: bool = False
    submission: SubmissionClaim | None = None


@dataclass
class _PendingExchange:
    pending_message_id: int
    thread_id: int
    sequence_index: int
    frontier_message_id: int
    root_user_message_id: int | None
    scope: ToolScope
    scope_fingerprint: str
    output_items: tuple[ProviderOutputItem, ...] = ()
    calls: dict[int, StagedToolCall] = field(default_factory=dict)
    results: dict[int, TerminalToolResult] = field(default_factory=dict)
    tool_execution_started: bool = False
    cancelled: bool = False
    context_tokens: int | None = None


__all__ = [
    "AppendUserMessageInput",
    "ConversationLiveEvent",
    "ConversationSnapshot",
    "ConversationUsageOverview",
    "CreateConversationThreadInput",
    "PendingSampling",
    "SubmissionClaim",
    "ThreadPausedError",
    "_PendingExchange",
    "_ThreadControl",
    "_utc_now",
]
