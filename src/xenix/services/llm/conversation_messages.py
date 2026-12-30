"""Message row construction, provider history projection, and frontier validation."""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Callable
from datetime import date
from typing import Any

from ...exceptions import ValidationError
from .. import answer_ui
from ..storage.models import (
    ConversationMessageKind,
    ConversationMessageRow,
    ConversationToolResultStatus,
)
from .compaction import compacted_history
from .conversation_models import ConversationSnapshot, _PendingExchange, _utc_now
from .messages import AssistantOutputItem, blocks_from_payload
from .providers import ProviderMessage
from .tool_protocol import (
    MAX_EXCHANGE_RESULT_BYTES,
    InvalidToolArguments,
    canonical_json_bytes,
    canonical_tool_result_value,
)
from .tool_registry import AgentToolRegistry


def build_final_message_rows(
    exchange: _PendingExchange,
    sequence: int,
) -> list[ConversationMessageRow]:
    rows: list[ConversationMessageRow] = []
    for item in exchange.output_items:
        if isinstance(item, AssistantOutputItem):
            rows.append(
                ConversationMessageRow(
                    thread_id=exchange.thread_id,
                    sequence_index=sequence,
                    kind=ConversationMessageKind.ASSISTANT,
                    text=item.text,
                    reasoning=item.reasoning,
                    refusal=item.refusal,
                    created_at=_utc_now(),
                )
            )
            sequence += 1
    for call in exchange.calls.values():
        # Preserve undecodable arguments verbatim for history and replay;
        # they must never appear to be a successfully decoded empty object.
        content_payload = {"tool_name": call.tool_name, "provider_name": call.provider_name}
        if isinstance(call.arguments, InvalidToolArguments):
            content_payload["raw_arguments"] = call.arguments.raw_text
            arguments_payload = None
        else:
            arguments_payload = dict(call.arguments)
        rows.append(
            ConversationMessageRow(
                id=call.staged_call_id,
                thread_id=exchange.thread_id,
                sequence_index=sequence,
                kind=ConversationMessageKind.TOOL_CALL,
                # ``tool_name`` is canonical registry identity; the
                # provider-facing name is adapter pairing data needed for
                # faithful replay and belongs in this immutable payload.
                content_payload=content_payload,
                provider_call_id=call.provider_call_id,
                tool_id=call.tool_name,
                contract_version="v1",
                arguments_payload=arguments_payload,
                scope_fingerprint=call.scope_fingerprint,
                created_at=_utc_now(),
            )
        )
        sequence += 1
    for call in exchange.calls.values():
        result = exchange.results[call.staged_call_id]
        rows.append(
            ConversationMessageRow(
                thread_id=exchange.thread_id,
                sequence_index=sequence,
                kind=ConversationMessageKind.TOOL_RESULT,
                content_payload={"tool_name": call.tool_name},
                tool_call_message_id=call.staged_call_id,
                result_status=ConversationToolResultStatus(result.status),
                value_payload=result.value,
                # New failures are their own typed canonical value.  Keep
                # this legacy column empty rather than duplicating a
                # competing failure summary.
                error_summary=None,
                created_at=_utc_now(),
            )
        )
        sequence += 1
    if not rows:
        raise ValidationError("LLM output produced no final Message.")
    return rows


_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def today_line(day: date) -> str:
    # Date only: a clock time would change every request and defeat the provider's prompt cache.
    return f"Today is {_WEEKDAYS[day.weekday()]}, {day.isoformat()} (the user's local date)."


def build_provider_messages(
    snapshot: ConversationSnapshot,
    *,
    tool_registry: AgentToolRegistry,
    context_messages_provider: Callable[[ConversationSnapshot], list[ProviderMessage]] | None = None,
    today: Callable[[], date] = date.today,
) -> list[ProviderMessage]:
    prompt = snapshot.thread.system_prompt
    marker = answer_ui.interactive_prompt(prompt)
    interactive = marker is not None
    if marker is not None and not answer_ui.enabled():
        prompt = prompt.partition(marker)[0].rstrip()
    prompt = f"{prompt.rstrip()}\n\n{today_line(today())}"
    rows: list[ProviderMessage] = [ProviderMessage(role="system", content=prompt)]
    if context_messages_provider is not None:
        # Composition injects provider-neutral contextual instructions.
        # They are derived from finalized Messages only and never mutate
        # the canonical conversation or introduce a Harness dependency.
        rows.extend(context_messages_provider(snapshot))
    history = compacted_history(
        [row for row in snapshot.messages if row.kind is not ConversationMessageKind.PENDING_LLM_SAMPLING],
        snapshot.compactions,
    )
    if history.summary is not None:
        rows.append(history.summary)
    messages = deque(history.rows)
    calls_by_id = {row.id: row for row in messages if row.kind is ConversationMessageKind.TOOL_CALL}
    while messages:
        row = messages.popleft()
        if row.kind in (ConversationMessageKind.USER, ConversationMessageKind.CLIENT_CONTROL):
            rows.append(
                ProviderMessage(
                    role="user",
                    content="",
                    content_blocks=list(blocks_from_payload(row.content_payload)),
                    source_message_id=row.id,
                )
            )
        elif row.kind in (ConversationMessageKind.ASSISTANT, ConversationMessageKind.TOOL_CALL):
            calls = [row] if row.kind is ConversationMessageKind.TOOL_CALL else []
            while messages and messages[0].kind is ConversationMessageKind.TOOL_CALL:
                calls.append(messages.popleft())
            turn = _assistant_turn(row, calls, tool_registry)
            if interactive and turn.content:
                turn.content = answer_ui.visible_text(turn.content, snapshot.thread.system_prompt)
            rows.append(turn)
        elif row.kind is ConversationMessageKind.TOOL_RESULT and row.tool_call_message_id is not None:
            call = calls_by_id.get(row.tool_call_message_id)
            if call is not None:
                rows.append(
                    ProviderMessage(
                        role="tool",
                        tool_result_value=row_canonical_tool_result_value(row),
                        provider_payload={"tool_call_id": call.provider_call_id or ""},
                        source_message_id=row.id,
                    )
                )
    return rows


def _assistant_turn(
    row: ConversationMessageRow,
    calls: list[ConversationMessageRow],
    registry: AgentToolRegistry,
) -> ProviderMessage:
    """One wire turn covers an optional assistant row and all immediately following calls."""
    payload: dict[str, Any] = {}
    if calls:
        payload["tool_calls"] = [provider_call_payload(call, registry) for call in calls]
    if row.kind is ConversationMessageKind.TOOL_CALL:
        return ProviderMessage(role="assistant", content="", provider_payload=payload, source_message_id=row.id)
    if row.reasoning:
        payload["reasoning_content"] = row.reasoning
    if row.refusal:
        payload["refusal"] = row.refusal
    return ProviderMessage(
        role="assistant",
        content=row.text or "",
        content_blocks=list(blocks_from_payload(row.content_payload)),
        provider_payload=payload,
        source_message_id=row.id,
    )


def provider_call_payload(call: ConversationMessageRow, tool_registry: AgentToolRegistry) -> dict[str, Any]:
    payload = call.content_payload if isinstance(call.content_payload, dict) else {}
    raw_provider_name = payload.get("provider_name")
    if isinstance(raw_provider_name, str) and raw_provider_name.strip():
        provider_name = raw_provider_name.strip()
    else:
        # v14-to-v15 rows written before the provider-name preservation
        # repair contain only the canonical registry name.  The LLM-owned
        # registry is the only compatible fallback authority; new rows
        # always persist the provider-facing name above.
        tool_name = (call.tool_id or "").strip()
        try:
            provider_name = tool_registry.get(tool_name).provider_name
        except ValidationError:
            provider_name = tool_name
    return {
        "id": call.provider_call_id or "",
        "type": "function",
        "function": {
            "name": provider_name,
            "arguments": (
                payload["raw_arguments"]
                if "raw_arguments" in payload
                else json.dumps(call.arguments_payload or {}, ensure_ascii=False, separators=(",", ":"))
            ),
        },
    }


def row_canonical_tool_result_value(result: ConversationMessageRow) -> Any:
    status = getattr(result, "result_status", None)
    failed = status is ConversationToolResultStatus.FAILED or getattr(status, "value", status) == "failed"
    return canonical_tool_result_value(
        value=result.value_payload,
        failed=failed,
        legacy_error_summary=result.error_summary,
    )


def validate_exchange_result_budget(exchange: _PendingExchange) -> None:
    total = 0
    for result in exchange.results.values():
        envelope = {
            "status": result.status,
            "value": result.value,
        }
        total += len(canonical_json_bytes(envelope))
    if total > MAX_EXCHANGE_RESULT_BYTES:
        raise ValidationError("The staged Tool Result exchange exceeds its byte limit.")


def validate_user_append_messages(
    messages: list[ConversationMessageRow],
    expected_frontier_id: int | None,
) -> None:
    if any(row.kind is ConversationMessageKind.PENDING_LLM_SAMPLING for row in messages):
        raise ValidationError("Cannot append a User Message while LLM sampling is pending.")
    frontier_id = messages[-1].id if messages else None
    if frontier_id != expected_frontier_id:
        raise ValidationError("The requested User frontier is stale.")
