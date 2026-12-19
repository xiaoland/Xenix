"""Conversation data models shared by the LLM conversation boundary.

These typed values cross the Conversation boundary: inputs, snapshots,
submission claims, live events, and the process-local control/exchange types.
They are independent of the service so ``LLMConversationService`` can stay a
narrow canonical writer.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import field_validator
from sqlmodel import Field, SQLModel

from ...exceptions import ValidationError
from ...observability import LLMUsageAggregate
from ..storage.models import ConversationMessageRow, ConversationThreadRow, ConversationToolResultStatus
from .messages import (
    CanonicalMessageBlock,
    ProviderOutputItem,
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


class UserMessageReplacement(SQLModel):
    message_id: int
    confirmed_following_ids: tuple[int, ...] = ()
    retained_dataset_ids: tuple[int, ...] | None = None


class AppendUserMessageInput(SQLModel):
    thread_id: int
    client_submission_id: str
    content_blocks: list[CanonicalMessageBlock] = Field(default_factory=list)
    replacement: UserMessageReplacement | None = None

    @field_validator("content_blocks", mode="before")
    @classmethod
    def _parse_content_blocks(cls, value: Any) -> list[CanonicalMessageBlock]:
        return list(normalize_message_blocks(value))


class ConversationSnapshot(SQLModel):
    thread: ConversationThreadRow
    messages: list[ConversationMessageRow] = Field(default_factory=list)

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
    staged_calls: tuple[StagedToolCall, ...] = ()
    has_assistant_output: bool = False


@dataclass(frozen=True)
class ConversationLiveEvent:
    kind: Literal["sampling_started", "retry", "tool_progress"]
    pending_message_id: int
    retry: LLMRetryEvent | None = None
    staged_call_id: int | None = None


class ThreadPausedError(ValidationError):
    """A runtime-only Thread pause prevented a new LLM provider request."""

    def __init__(self, thread_id: int) -> None:
        super().__init__(
            f"LLM sampling is paused for Thread '{thread_id}'.",
            error_code="llm_thread_paused",
        )


@dataclass
class _ThreadControl:
    """Process-local pause state; never persisted as Conversation state."""

    paused: bool = False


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
