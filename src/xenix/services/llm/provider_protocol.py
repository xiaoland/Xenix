"""Typed provider request, output and stream contracts shared across adapters."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import field_validator
from sqlmodel import Field, SQLModel

from ...exceptions import ValidationError
from .messages import (
    AssistantOutputItem,
    CanonicalMessageBlock,
    ProviderOutputItem,
    ToolCallOutputItem,
    normalize_message_blocks,
    output_items_are_ordered,
)
from .tool_protocol import (
    AgentToolSpec as _ToolDefinition,
)
from .tool_protocol import (
    InvalidToolArguments,
)


class ProviderMessage(SQLModel):
    role: str
    # ``content`` remains a compatibility projection for scripted/custom
    # providers.  Wire adapters prefer the typed canonical blocks below and
    # derive their own provider text from them.
    content: str = ""
    content_blocks: list[CanonicalMessageBlock] = Field(default_factory=list)
    # Direct canonical value for a Tool Result.  Unlike ``content``, this is
    # not a provider wire encoding; each adapter chooses its own carrier.
    tool_result_value: Any = None
    provider_payload: dict[str, Any] = Field(default_factory=dict)
    source_message_id: int | None = None

    @field_validator("content_blocks", mode="before")
    @classmethod
    def _parse_content_blocks(cls, value: Any) -> list[CanonicalMessageBlock]:
        return list(normalize_message_blocks(value))


class ProviderToolCall(SQLModel):
    """A requested Tool identity; the registry resolves wire names at staging."""

    provider_call_id: str
    tool_name: str
    provider_name: str | None = None
    arguments: dict[str, Any] | InvalidToolArguments = Field(default_factory=dict)
    stream_index: int | None = None


class ProviderResponse(SQLModel):
    assistant_content_blocks: list[dict[str, Any]] = Field(default_factory=list)
    tool_calls: list[ProviderToolCall] = Field(default_factory=list)
    usage_payload: dict[str, Any] | None = None
    # The provider stopped at its output limit, so the text ends early.
    truncated: bool = False
    raw_payload: dict[str, Any] = Field(default_factory=dict)
    output_items: list[ProviderOutputItem] = Field(default_factory=list)

    def model_post_init(self, __context: object) -> None:
        # Scripted providers and older callers may still construct the legacy
        # parallel fields.  Normalize that shape at the DTO boundary; wire
        # adapters always populate output_items directly.
        if self.output_items:
            if not output_items_are_ordered(self.output_items):
                raise ValidationError("Provider output items are not ordered.")
            return
        items: list[ProviderOutputItem] = []
        if self.assistant_content_blocks:
            blocks = normalize_message_blocks(self.assistant_content_blocks)
            items.append(AssistantOutputItem(content_blocks=blocks))
        items.extend(
            ToolCallOutputItem(
                provider_call_id=call.provider_call_id,
                tool_name=call.tool_name,
                provider_name=call.provider_name or "",
                arguments=copy.deepcopy(call.arguments),
                stream_index=call.stream_index,
            )
            for call in self.tool_calls
        )
        if items:
            self.output_items = items


@dataclass(frozen=True)
class ProviderStreamEvent:
    delta_text: str = ""
    tool_call_delta: bool = False
    response: ProviderResponse | None = None
    raw_payload: dict[str, Any] = field(default_factory=dict)

    answer_progress: bool = False
    # Cumulative visible text of the current attempt, for display only. "" withdraws it.
    text_preview: str | None = None
    preview_document: bool = False

    @property
    def is_tool_call_delta(self) -> bool:
        return self.tool_call_delta


@dataclass(frozen=True)
class LLMRetryEvent:
    attempt_number: int
    max_attempts: int
    reason: str
    error_summary: str
    error_code: str | None = None

    def to_payload(self) -> dict[str, str | int]:
        payload: dict[str, str | int] = {
            "attempt_number": self.attempt_number,
            "max_attempts": self.max_attempts,
            "reason": self.reason,
            "error_summary": self.error_summary,
        }
        if self.error_code:
            payload["error_code"] = self.error_code
        return payload


@dataclass(frozen=True)
class LLMRequestMetadata:
    provider_name: str
    model: str


class AgentProvider(Protocol):
    def complete(
        self,
        messages: list[ProviderMessage],
        tools: list[_ToolDefinition],
    ) -> ProviderResponse: ...
