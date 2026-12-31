"""Pure chatbot presentation and composer-state boundaries.

These functions project canonical Chatbot events into display data (HTML-ready
text, visible blocks, translated labels) without constructing or touching Qt
widgets.  Display blocks are typed pydantic models instead of raw ``dict`` so the
presentation boundary has explicit field access; upstream JSON is coerced here
once, then the rest of the Chatbot UI works with ``ChatbotBlock`` values.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field
from PySide6.QtCore import QCoreApplication

from ...exceptions import report_exception
from ...services.agent import ChatbotEvent, ChatbotEventAuthor, ChatbotEventKind

ArtifactResolver = Callable[[str], Any]
SourceAttachmentTargetResolver = Callable[["ChatbotBlock"], str | None]

SUPPORTED_DATASET_SUFFIXES = {".csv", ".xlsx", ".xls"}


class ComposerAttachmentStatus(StrEnum):
    PENDING = "pending"
    READY = "ready"
    FAILED = "failed"


@dataclass
class ComposerAttachmentState:
    path: str
    status: ComposerAttachmentStatus = ComposerAttachmentStatus.PENDING
    error: str | None = None
    label: str | None = None


class UsagePayload(BaseModel):
    """Typed token-usage payload rendered by ``UsageOverviewItem``.

    The upstream event may carry additional fields; ``extra="allow"`` keeps them
    while giving the three values Xenix renders a typed, defaulted shape.
    """

    model_config = ConfigDict(extra="allow")

    input_tokens: int = 0
    conversation_id: str | None = None
    cached_input_tokens: int = 0
    output_tokens: int = 0


class RetryEvent(BaseModel):
    """One LLM connection retry event carried in a connection detail block."""

    model_config = ConfigDict(extra="allow")

    attempt_number: int | None = None
    max_attempts: int | None = None
    error_code: str = ""
    error_summary: str = ""


class ChatbotBlock(BaseModel):
    """A typed display block consumed by the Chatbot timeline/composer.

    ``extra="allow"`` tolerates the historical, heterogeneous block payload
    while giving the fields Xenix renders an explicit, typed shape.  It is a
    presentation value only; local paths are allowed here because they never
    cross the provider boundary.
    """

    model_config = ConfigDict(extra="allow")

    type: str
    text: str = ""
    message: str = ""
    path: str = ""
    file_name: str = ""
    file_path: str = ""
    artifact_id: int | None = None
    dataset_id: int | None = None
    name: str = ""
    operation_name: str = ""
    generation: int = 0
    created_at: str = ""
    inputs: list[dict[str, Any]] = Field(default_factory=list)
    parameters_payload: dict[str, Any] = Field(default_factory=dict)
    agent_explanation: str | None = None
    is_openable: bool = False
    chatbot_source_projection: bool = False
    chatbot_visible: bool | None = None
    visible: bool | None = None
    tool_name: str = ""
    arguments_text: str = ""
    status: str = ""
    error_summary: str = ""
    source_group_id: int | None = None
    retry_events: list[RetryEvent] = Field(default_factory=list)


def coerce_blocks(values: Iterable[Any]) -> list[ChatbotBlock]:
    """Convert upstream JSON/dict blocks into typed ``ChatbotBlock`` values."""

    return [
        block if isinstance(block, ChatbotBlock) else ChatbotBlock.model_validate(block)
        for block in values
        if isinstance(block, (Mapping, ChatbotBlock))
    ]


def render_content_blocks(
    blocks: list[ChatbotBlock],
    *,
    source_attachment_target_resolver: SourceAttachmentTargetResolver | None = None,
) -> str:
    parts: list[str] = []
    for block in blocks:
        block_type = block.type
        if block_type in {"text", "markdown"}:
            parts.append(block.text)
        elif block_type == "ui_error":
            message = block.message
            parts.append(
                QCoreApplication.translate("ThreadDetailView", "Error: {message}").format(
                    message=message
                )
            )
        elif block_type == "file":
            file_path = Path(block.path)
            parts.append(f"`{file_path.name}`")
        elif block_type == "source_attachment":
            parts.append(_source_attachment_markdown(block, source_attachment_target_resolver))
        elif block_type == "dataset":
            # Canonical DatasetBlocks are provider/context facts, not raw
            # Chatbot attachments.  Harness enrichment supplies a separate
            # UI-only source_attachment block when one can be resolved.
            continue
        elif block_type == "dataset_audit":
            parts.append(_dataset_audit_markdown(block))
        elif block_type == "step_confirmation":
            parts.append(block.text)
        elif block_type == "thinking":
            text = block.text
            if text and text != "Thinking...":
                parts.append(text)
            else:
                parts.append(QCoreApplication.translate("ThreadDetailView", "Thinking..."))
        elif block_type == "tool_execution":
            parts.append(f"### {_markdown_code(block.tool_name)}　{translate_tool_status(block.status)}")
            parts.append(QCoreApplication.translate("ToolCallItem", "Arguments"))
            parts.append(f"```json\n{block.arguments_text}\n```")
            if block.text:
                label = (
                    QCoreApplication.translate("ToolCallItem", "Error") if block.status == "failed"
                    else QCoreApplication.translate("ToolCallItem", "Result")
                )
                parts.extend((label, block.text))
        elif block_type == "tool_event_summary":
            parts.append(translate_tool_summary(block.text))
        elif block_type == "tool_call":
            tool_name = block.tool_name or QCoreApplication.translate("ThreadDetailView", "tool")
            parts.append(
                QCoreApplication.translate("ThreadDetailView", "Calling `{tool_name}`...").format(
                    tool_name=tool_name
                )
            )
        elif block_type == "tool_call_result":
            tool_name = block.tool_name or QCoreApplication.translate("ThreadDetailView", "tool")
            status = block.status or "completed"
            error_summary = block.error_summary.strip()
            text = QCoreApplication.translate(
                "ThreadDetailView", "`{tool_name}` {status}."
            ).format(tool_name=tool_name, status=translate_tool_status(status))
            if error_summary:
                text = f"{text} {error_summary}"
            parts.append(text)
    return "\n\n".join(part for part in parts if part)


def _source_attachment_markdown(
    block: ChatbotBlock, resolver: SourceAttachmentTargetResolver | None,
) -> str:
    file_name = block.file_name.strip()
    if not file_name or not chatbot_block_is_visible(block):
        return ""
    label = escape_markdown_link_label(file_name)
    if not block.chatbot_source_projection:
        return f"[{label}](artifact://{block.artifact_id})" if block.artifact_id else f"`{file_name}`"
    target = None
    if block.is_openable and resolver is not None:
        try:
            target = resolver(block)
        except Exception as exc:
            report_exception(exc)
    target = safe_ui_open_target(target)
    return f"[{label}]({target})" if target else f"`{file_name}`"


def _dataset_audit_markdown(block: ChatbotBlock) -> str:
    lines = [
        f"### {QCoreApplication.translate('DatasetAudit', 'Dataset audit')}",
        "",
        QCoreApplication.translate(
            "DatasetAudit", "Dataset: `{name}` (`{dataset_id}`)"
        ).format(name=_markdown_code(block.name), dataset_id=_markdown_code(str(block.dataset_id))),
        QCoreApplication.translate("DatasetAudit", "Generation: {generation}").format(
            generation=block.generation
        ),
        QCoreApplication.translate(
            "DatasetAudit", "Recorded operation: `{operation}`"
        ).format(operation=_markdown_code(block.operation_name)),
        QCoreApplication.translate("DatasetAudit", "Recorded at: {created_at}").format(
            created_at=block.created_at
        ),
    ]
    if block.inputs:
        lines.extend(["", f"#### {QCoreApplication.translate('DatasetAudit', 'Inputs')}"])
        for item in block.inputs:
            position = int(item.get("position", 0)) + 1
            input_line = QCoreApplication.translate(
                "DatasetAudit", "Input {position}: `{name}` (`{dataset_id}`)"
            ).format(
                position=position,
                name=_markdown_code(str(item.get("name") or "")),
                dataset_id=_markdown_code(str(item.get("dataset_id") or "")),
            )
            alias = str(item.get("alias") or "").strip()
            if alias:
                input_line += " — " + QCoreApplication.translate(
                    "DatasetAudit", "alias `{alias}`"
                ).format(alias=_markdown_code(alias))
            lines.append(f"- {input_line}")
    explanation = (block.agent_explanation or "").strip()
    if explanation:
        lines.extend(
            [
                "",
                f"#### {QCoreApplication.translate('DatasetAudit', 'Agent-authored explanation')}",
                f"*{QCoreApplication.translate('DatasetAudit', 'Not system-verified.')}*",
                "",
                explanation,
            ]
        )
    if block.parameters_payload:
        lines.extend(
            [
                "",
                f"#### {QCoreApplication.translate('DatasetAudit', 'Recorded parameters')}",
                "```json",
                json.dumps(block.parameters_payload, ensure_ascii=False, indent=2, default=str),
                "```",
            ]
        )
    return "\n".join(lines)


def _markdown_code(value: str) -> str:
    return value.replace("`", "\\`")


def chatbot_block_is_visible(block: ChatbotBlock) -> bool:
    """Apply the Harness/UI-only presentation hint with legacy compatibility."""

    if block.chatbot_visible is not None:
        return block.chatbot_visible
    if block.visible is not None:
        return block.visible
    return True


def assistant_display_blocks(
    blocks: list[ChatbotBlock],
    *,
    text: str | None = None,
    refusal: str | None = None,
) -> list[ChatbotBlock]:
    """Choose the Assistant content that the current product renders.

    The event projection deliberately carries reasoning and refusal fields
    unchanged.  Only this UI projection drops reasoning; a refusal is shown as
    ordinary assistant text until a dedicated refusal treatment exists.
    """

    display_blocks: list[ChatbotBlock] = []
    seen_text: set[str] = set()
    for block in blocks:
        block_type = block.type.strip().lower()
        block_text = block.text.strip()
        if block_type in {"text", "markdown"} and block_text:
            display_blocks.append(block)
            seen_text.add(block_text)
        elif block_type == "refusal" and block_text:
            display_blocks.append(ChatbotBlock(type="text", text=block_text))
            seen_text.add(block_text)

    for value in (text, refusal):
        normalized = str(value or "").strip()
        if normalized and normalized not in seen_text:
            display_blocks.append(ChatbotBlock(type="text", text=normalized))
            seen_text.add(normalized)
    return display_blocks


def event_display_blocks(event: ChatbotEvent) -> list[ChatbotBlock]:
    """Return blocks for one event without changing the event projection."""

    author = getattr(getattr(event, "author", None), "value", getattr(event, "author", None))
    kind = getattr(getattr(event, "kind", None), "value", getattr(event, "kind", None))
    blocks = [
        block
        for block in coerce_blocks(event.content_blocks)
        if block.type.strip().lower() != "dataset"
        and (block.type.strip().lower() != "source_attachment" or chatbot_block_is_visible(block))
    ]
    if str(kind) == ChatbotEventKind.TEXT.value and str(author) == ChatbotEventAuthor.ASSISTANT.value:
        if event.interactive_answer is not None:
            return [ChatbotBlock(type="markdown", text=event.interactive_answer.prose)]
        return assistant_display_blocks(blocks, text=event.text, refusal=event.refusal)
    return blocks


def escape_markdown_link_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def safe_ui_open_target(value: Any) -> str | None:
    """Accept only opaque URI capabilities, never a local path in Markdown."""

    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or any(char in value for char in "\r\n"):
        return None
    lowered = value.lower()
    if lowered.startswith("file:") or value.startswith(("/", "\\")):
        return None
    if len(value) >= 2 and value[1] == ":" and value[0].isalpha():
        return None
    return value


def translate_tool_status(status: str) -> str:
    normalized = status.strip().lower()
    if normalized == "pending":
        return QCoreApplication.translate("ThreadDetailView", "pending")
    if normalized in {"completed", "succeeded"}:
        return QCoreApplication.translate("ThreadDetailView", "completed")
    if normalized == "failed":
        return QCoreApplication.translate("ThreadDetailView", "failed")
    if normalized == "cancelled":
        return QCoreApplication.translate("ThreadDetailView", "cancelled")
    if normalized == "running":
        return QCoreApplication.translate("ThreadDetailView", "running")
    if normalized == "requested":
        return QCoreApplication.translate("ThreadDetailView", "requested")
    return status


_TOOL_SUMMARIES = {
    "Running tool...": lambda: QCoreApplication.translate("ToolCallItem", "Running tool..."),
    "Ran tool": lambda: QCoreApplication.translate("ToolCallItem", "Ran tool"),
    "Earlier messages were summarized to keep this analysis going": lambda: QCoreApplication.translate(
        "ToolCallItem", "Earlier messages were summarized to keep this analysis going"
    ),
    "Cancelled tool run": lambda: QCoreApplication.translate("ToolCallItem", "Cancelled tool run"),
    "Searching knowledge...": lambda: QCoreApplication.translate("ToolCallItem", "Searching knowledge..."),
    "Searched knowledge": lambda: QCoreApplication.translate("ToolCallItem", "Searched knowledge"),
    "Failed to search knowledge": lambda: QCoreApplication.translate("ToolCallItem", "Failed to search knowledge"),
    "Cancelled knowledge search": lambda: QCoreApplication.translate("ToolCallItem", "Cancelled knowledge search"),
    "Inspecting dataset...": lambda: QCoreApplication.translate("ToolCallItem", "Inspecting dataset..."),
    "Inspected dataset": lambda: QCoreApplication.translate("ToolCallItem", "Inspected dataset"),
    "Cancelled dataset inspection": lambda: QCoreApplication.translate("ToolCallItem", "Cancelled dataset inspection"),
    "Integrating data...": lambda: QCoreApplication.translate("ToolCallItem", "Integrating data..."),
    "Integrated data": lambda: QCoreApplication.translate("ToolCallItem", "Integrated data"),
    "Cancelled data integration": lambda: QCoreApplication.translate("ToolCallItem", "Cancelled data integration"),
    "Profiling dataset...": lambda: QCoreApplication.translate("ToolCallItem", "Profiling dataset..."),
    "Profiled dataset": lambda: QCoreApplication.translate("ToolCallItem", "Profiled dataset"),
    "Cancelled dataset profile": lambda: QCoreApplication.translate("ToolCallItem", "Cancelled dataset profile"),
    "Drawing graph...": lambda: QCoreApplication.translate("ToolCallItem", "Drawing graph..."),
    "Drew graph": lambda: QCoreApplication.translate("ToolCallItem", "Drew graph"),
    "Cancelled graph drawing": lambda: QCoreApplication.translate("ToolCallItem", "Cancelled graph drawing"),
    "Cleaning dataset...": lambda: QCoreApplication.translate("ToolCallItem", "Cleaning dataset..."),
    "Cleaned dataset": lambda: QCoreApplication.translate("ToolCallItem", "Cleaned dataset"),
    "Cancelled dataset cleaning": lambda: QCoreApplication.translate("ToolCallItem", "Cancelled dataset cleaning"),
    "Querying dataset...": lambda: QCoreApplication.translate("ToolCallItem", "Querying dataset..."),
    "Queried dataset": lambda: QCoreApplication.translate("ToolCallItem", "Queried dataset"),
    "Cancelled dataset query": lambda: QCoreApplication.translate("ToolCallItem", "Cancelled dataset query"),
    "Transforming dataset...": lambda: QCoreApplication.translate("ToolCallItem", "Transforming dataset..."),
    "Transformed dataset": lambda: QCoreApplication.translate("ToolCallItem", "Transformed dataset"),
    "Cancelled dataset transformation": lambda: QCoreApplication.translate("ToolCallItem", "Cancelled dataset transformation"),
    "Generating sample data...": lambda: QCoreApplication.translate("ToolCallItem", "Generating sample data..."),
    "Generated sample data": lambda: QCoreApplication.translate("ToolCallItem", "Generated sample data"),
    "Cancelled sample data generation": lambda: QCoreApplication.translate(
        "ToolCallItem", "Cancelled sample data generation"
    ),
    "Selecting features...": lambda: QCoreApplication.translate("ToolCallItem", "Selecting features..."),
    "Selected features": lambda: QCoreApplication.translate("ToolCallItem", "Selected features"),
    "Cancelled feature selection": lambda: QCoreApplication.translate("ToolCallItem", "Cancelled feature selection"),
    "Loading model metadata...": lambda: QCoreApplication.translate("ToolCallItem", "Loading model metadata..."),
    "Loaded model metadata": lambda: QCoreApplication.translate("ToolCallItem", "Loaded model metadata"),
    "Cancelled model metadata lookup": lambda: QCoreApplication.translate("ToolCallItem", "Cancelled model metadata lookup"),
    "Training model...": lambda: QCoreApplication.translate("ToolCallItem", "Training model..."),
    "Trained model": lambda: QCoreApplication.translate("ToolCallItem", "Trained model"),
    "Cancelled model training": lambda: QCoreApplication.translate("ToolCallItem", "Cancelled model training"),
    "Tuning model...": lambda: QCoreApplication.translate("ToolCallItem", "Tuning model..."),
    "Tuned model": lambda: QCoreApplication.translate("ToolCallItem", "Tuned model"),
    "Model tuning running in background": lambda: QCoreApplication.translate("ToolCallItem", "Model tuning running in background"),
    "Cancelled model tuning": lambda: QCoreApplication.translate("ToolCallItem", "Cancelled model tuning"),
    "Applying model...": lambda: QCoreApplication.translate("ToolCallItem", "Applying model..."),
    "Applied model": lambda: QCoreApplication.translate("ToolCallItem", "Applied model"),
    "Model training running in background": lambda: QCoreApplication.translate("ToolCallItem", "Model training running in background"),
    "Model apply running in background": lambda: QCoreApplication.translate("ToolCallItem", "Model apply running in background"),
    "Checking model task...": lambda: QCoreApplication.translate("ToolCallItem", "Checking model task..."),
    "Checked model task": lambda: QCoreApplication.translate("ToolCallItem", "Checked model task"),
    "Cancelled model task check": lambda: QCoreApplication.translate("ToolCallItem", "Cancelled model task check"),
    "Cancelled model apply": lambda: QCoreApplication.translate("ToolCallItem", "Cancelled model apply"),
}


def translate_tool_summary(summary: str) -> str:
    translate = _TOOL_SUMMARIES.get(summary)
    return translate() if translate is not None else summary


def format_token_count(value: int) -> str:
    if value <= 999:
        return str(max(0, value))
    rounded_tenths = (value + 50) // 100
    return f"{rounded_tenths / 10:.1f}k"


def usage_overview_text(payload: UsagePayload | None) -> str:
    payload = payload or UsagePayload()
    input_text = format_token_count(payload.input_tokens)
    if payload.cached_input_tokens > 0:
        input_text += QCoreApplication.translate(
            "UsageOverviewItem",
            " ({cached} cached)",
        ).format(cached=format_token_count(payload.cached_input_tokens))
    text = QCoreApplication.translate(
        "UsageOverviewItem",
        "↑ {input}    ↓ {output}",
    ).format(
        input=input_text,
        output=format_token_count(payload.output_tokens),
    )
    return text


def connection_retry_events(detail_blocks: list[ChatbotBlock]) -> list[RetryEvent]:
    for block in detail_blocks:
        if block.type != "llm_connection_retry":
            continue
        return block.retry_events
    return []


def connection_attempt_counts(detail_blocks: list[ChatbotBlock]) -> tuple[int, int]:
    retry_events = connection_retry_events(detail_blocks)
    last_event = retry_events[-1] if retry_events else RetryEvent()
    attempt_number = last_event.attempt_number or 1
    max_attempts = last_event.max_attempts or attempt_number
    return attempt_number, max_attempts


__all__ = [
    "ArtifactResolver",
    "SourceAttachmentTargetResolver",
    "SUPPORTED_DATASET_SUFFIXES",
    "ComposerAttachmentStatus",
    "ComposerAttachmentState",
    "UsagePayload",
    "RetryEvent",
    "ChatbotBlock",
    "coerce_blocks",
    "render_content_blocks",
    "chatbot_block_is_visible",
    "assistant_display_blocks",
    "event_display_blocks",
    "escape_markdown_link_label",
    "safe_ui_open_target",
    "translate_tool_status",
    "translate_tool_summary",
    "format_token_count",
    "usage_overview_text",
    "connection_retry_events",
    "connection_attempt_counts",
]
