"""Map a Chat Completions payload and streamed deltas to the same ordered output."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from ...exceptions import ValidationError
from .messages import (
    AssistantOutputItem,
    ProviderOutputItem,
    ToolCallOutputItem,
    blocks_to_markdown,
)
from .provider_protocol import (
    ProviderMessage,
    ProviderResponse,
    ProviderStreamEvent,
    ProviderToolCall,
)
from .tool_protocol import (
    MAX_TOOL_CALLS,
    InvalidToolArguments,
    ToolFailure,
    ensure_bounded_json,
    tool_failure_from_exception,
)


def _dict_get(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(key, default)
    return default


def parse_chat_completion(raw: object) -> ProviderResponse:
    if not isinstance(raw, dict):
        raise ValidationError("LLM provider response must be an object.")
    choices = raw.get("choices")
    if not isinstance(choices, list) or len(choices) != 1:
        raise ValidationError("LLM provider response must contain exactly one choice.")
    choice = choices[0]
    if not isinstance(choice, dict) or not isinstance(choice.get("message"), dict):
        raise ValidationError("LLM provider response choice/message shape is invalid.")
    return _assistant_response(
        choice["message"],
        usage_payload=_normalize_usage_payload(raw.get("usage")),
        raw_payload=raw,
        truncated=choice.get("finish_reason") == "length",
    )


def parse_chat_stream(chunks: Iterator[object]) -> Iterator[ProviderStreamEvent]:
    """Emit incremental text/call signals and one final response with the original chunks."""
    text_parts: list[str] = []
    reasoning_parts: list[str] = []
    refusal_parts: list[str] = []
    raw_chunks: list[dict[str, Any]] = []
    tool_call_accumulator: dict[int, _PartialCall] = {}
    usage_payload: dict[str, Any] | None = None
    truncated = False
    for chunk in chunks:
        if not isinstance(chunk, dict):
            raise ValidationError("LLM provider stream chunk must be an object.")
        raw_chunks.append(chunk)
        chunk_usage = _normalize_usage_payload(chunk.get("usage"))
        if chunk_usage is not None:
            usage_payload = chunk_usage
        delta = _stream_delta(chunk)
        if delta is None:
            continue
        truncated = truncated or chunk["choices"][0].get("finish_reason") == "length"
        content = _optional_text(delta, "content")
        reasoning = _optional_text(delta, "reasoning_content")
        refusal = _optional_text(delta, "refusal")
        if content:
            text_parts.append(content)
            # The LLMService buffers this event while a request may retry.
            yield ProviderStreamEvent(delta_text=content, raw_payload=chunk)
        if reasoning:
            reasoning_parts.append(reasoning)
        if refusal:
            refusal_parts.append(refusal)
        tool_call_deltas = delta.get("tool_calls")
        if tool_call_deltas is None:
            tool_call_deltas = []
        if not isinstance(tool_call_deltas, list):
            raise ValidationError("LLM provider stream tool_calls must be an array.")
        if tool_call_deltas:
            _accumulate_tool_call_deltas(tool_call_accumulator, tool_call_deltas)
            yield ProviderStreamEvent(tool_call_delta=True, raw_payload=chunk)

    text = "".join(text_parts)
    reasoning = "".join(reasoning_parts)
    refusal = "".join(refusal_parts)
    raw_message: dict[str, Any] = {
        "content": text or None,
        "reasoning_content": reasoning or None,
        "refusal": refusal or None,
        "tool_calls": _stream_tool_calls(tool_call_accumulator),
    }
    yield ProviderStreamEvent(
        response=_assistant_response(
            raw_message,
            usage_payload=usage_payload,
            raw_payload={"chunks": raw_chunks},
            truncated=truncated,
        )
    )


def _stream_delta(chunk: dict[str, Any]) -> dict[str, Any] | None:
    choices = chunk.get("choices")
    if choices is None or choices == []:
        # Some providers report usage in a terminal chunk without choices.
        return None
    if not isinstance(choices, list):
        raise ValidationError("LLM provider stream choices must be an array.")
    if len(choices) != 1:
        raise ValidationError("LLM provider stream must contain exactly one choice.")
    choice = choices[0]
    if not isinstance(choice, dict):
        raise ValidationError("LLM provider stream choice must be an object.")
    delta = choice.get("delta")
    if not isinstance(delta, dict):
        raise ValidationError("LLM provider stream delta must be an object.")
    return delta


def _assistant_response(
    message: dict[str, Any],
    *,
    usage_payload: dict[str, Any] | None,
    raw_payload: dict[str, Any],
    truncated: bool = False,
) -> ProviderResponse:
    content = _optional_text(message, "content")
    reasoning = _optional_text(message, "reasoning_content")
    refusal = _optional_text(message, "refusal")
    tool_calls: list[ProviderToolCall] = []
    output_items: list[ProviderOutputItem] = []
    if content or reasoning or refusal:
        output_items.append(AssistantOutputItem(text=content, reasoning=reasoning, refusal=refusal))
    for call in _tool_call_items(message.get("tool_calls")):
        output_items.append(call)
        tool_calls.append(
            ProviderToolCall(
                provider_call_id=call.provider_call_id,
                tool_name=call.tool_name,
                provider_name=call.provider_name,
                arguments=call.arguments,
                stream_index=call.stream_index,
            )
        )
    if not output_items:
        raise ValidationError(
            "LLM provider returned an empty assistant output without tool calls.",
            error_code="llm_empty_output",
        )
    content_blocks = [{"type": "markdown", "text": content}] if content else []
    return ProviderResponse(
        assistant_content_blocks=content_blocks,
        tool_calls=tool_calls,
        usage_payload=usage_payload,
        raw_payload=raw_payload,
        truncated=truncated,
        output_items=output_items,
    )


def _tool_call_items(raw_tool_calls: object) -> Iterator[ToolCallOutputItem]:
    if raw_tool_calls is None:
        return
    if not isinstance(raw_tool_calls, list):
        raise ValidationError("LLM provider tool_calls must be an array.")
    if len(raw_tool_calls) > MAX_TOOL_CALLS:
        raise ValidationError(
            f"LLM provider returned more than {MAX_TOOL_CALLS} tool calls.",
            error_code="llm_tool_call_limit_exceeded",
        )
    seen_ids: set[str] = set()
    for call in raw_tool_calls:
        if not isinstance(call, dict):
            raise ValidationError("LLM provider tool call must be an object.")
        call_id = call.get("id")
        if not isinstance(call_id, str) or not call_id.strip():
            raise ValidationError("LLM provider tool call ID cannot be blank.")
        call_id = call_id.strip()
        if call_id in seen_ids:
            raise ValidationError(f"LLM provider tool call ID '{call_id}' is duplicated.")
        seen_ids.add(call_id)
        yield _tool_call(call, call_id)


def _tool_call(call: dict[str, Any], call_id: str) -> ToolCallOutputItem:
    function = call.get("function")
    if not isinstance(function, dict):
        raise ValidationError("LLM provider tool call function must be an object.")
    provider_name = function.get("name")
    if not isinstance(provider_name, str) or not provider_name.strip():
        raise ValidationError("LLM provider tool name cannot be blank.")
    provider_name = provider_name.strip()
    raw_arguments = function.get("arguments", "{}")
    arguments = _parse_arguments(raw_arguments, provider_name)
    stream_index = call.get("index")
    if stream_index is not None and (
        isinstance(stream_index, bool) or not isinstance(stream_index, int) or stream_index < 0
    ):
        raise ValidationError("LLM provider tool call index is invalid.")
    return ToolCallOutputItem(
        provider_call_id=call_id,
        tool_name=provider_name,
        provider_name=provider_name,
        arguments=arguments,
        stream_index=stream_index,
    )


def _optional_text(value: dict[str, Any], key: str) -> str | None:
    raw = value.get(key)
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValidationError(f"LLM provider field '{key}' must be a string or null.")
    return raw


def _parse_arguments(raw_arguments: Any, tool_name: str) -> dict[str, Any] | InvalidToolArguments:
    raw_text = raw_arguments if isinstance(raw_arguments, str) else json.dumps(raw_arguments, ensure_ascii=False)
    if isinstance(raw_arguments, str):
        try:
            arguments = json.loads(raw_arguments)
        except json.JSONDecodeError as exc:
            return InvalidToolArguments(
                raw_text=raw_text,
                failure=ToolFailure(
                    code="llm_tool_arguments_invalid_json",
                    message=(
                        f"Tool call '{tool_name}' arguments are not valid JSON: {exc.msg} "
                        f"(line {exc.lineno}, column {exc.colno})."
                    ),
                    details={"line": exc.lineno, "column": exc.colno, "position": exc.pos},
                ),
            )
    else:
        arguments = raw_arguments
    try:
        ensure_bounded_json(arguments, label=f"Tool call '{tool_name}' arguments")
    except ValidationError as exc:
        return InvalidToolArguments(raw_text=raw_text, failure=tool_failure_from_exception(exc))
    return dict(arguments)


def _normalize_usage_payload(raw_usage: Any) -> dict[str, Any] | None:
    if not isinstance(raw_usage, dict):
        return None

    input_tokens = _int_or_none(raw_usage.get("prompt_tokens", raw_usage.get("input_tokens")))
    output_tokens = _int_or_none(raw_usage.get("completion_tokens", raw_usage.get("output_tokens")))
    total_tokens = _int_or_none(raw_usage.get("total_tokens"))
    prompt_details = raw_usage.get("prompt_tokens_details")
    input_details = raw_usage.get("input_tokens_details")
    cached_input_tokens = _int_or_none(
        _dict_get(prompt_details, "cached_tokens", _dict_get(input_details, "cached_tokens"))
    )

    if total_tokens is None and input_tokens is not None and output_tokens is not None:
        total_tokens = input_tokens + output_tokens

    if all(value is None for value in (input_tokens, output_tokens, total_tokens, cached_input_tokens)):
        return {"provider_usage": dict(raw_usage)}

    return {
        "input_tokens": input_tokens or 0,
        "cached_input_tokens": cached_input_tokens or 0,
        "output_tokens": output_tokens or 0,
        "total_tokens": total_tokens or 0,
        "provider_usage": dict(raw_usage),
    }


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


@dataclass
class _PartialCall:
    """IDs and names must remain stable. Only the arguments arrive in fragments."""

    call_id: str = ""
    name: str = ""
    arguments: str = ""

    def append(self, delta: dict[str, Any]) -> None:
        self.call_id = _stable_field(self.call_id, delta.get("id"), "call ID", strip=True)
        function = delta.get("function")
        if function is None:
            return
        if not isinstance(function, dict):
            raise ValidationError("LLM provider stream tool function must be an object.")
        self.name = _stable_field(self.name, function.get("name"), "name")
        arguments = function.get("arguments")
        if arguments is not None:
            if not isinstance(arguments, str):
                raise ValidationError("LLM provider stream tool arguments must be text.")
            self.arguments += arguments


def _stable_field(current: str, value: object, label: str, *, strip: bool = False) -> str:
    if value is None:
        return current
    if not isinstance(value, str):
        raise ValidationError(f"LLM provider stream tool {label} must be a string.")
    if strip:
        value = value.strip()
    if value and current and value != current:
        raise ValidationError(f"LLM provider stream tool {label} changed.")
    return value or current


def _accumulate_tool_call_deltas(accumulator: dict[int, _PartialCall], tool_call_deltas: list[object]) -> None:
    for delta in tool_call_deltas:
        if not isinstance(delta, dict):
            raise ValidationError("LLM provider stream tool call delta must be an object.")
        index = delta.get("index")
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise ValidationError("LLM provider stream tool call index is invalid.")
        accumulator.setdefault(index, _PartialCall()).append(delta)


def _stream_tool_calls(
    accumulator: dict[int, _PartialCall],
) -> list[dict[str, Any]]:
    """Assemble wire calls for the same parser used by complete responses."""
    indexes = sorted(accumulator)
    if indexes and indexes != list(range(len(indexes))):
        raise ValidationError("LLM provider stream tool call indexes must be contiguous from zero.")
    return [
        {
            "index": index,
            "id": accumulator[index].call_id,
            "type": "function",
            "function": {
                "name": accumulator[index].name,
                "arguments": accumulator[index].arguments,
            },
        }
        for index in indexes
    ]


def build_messages(rows: list[ProviderMessage]) -> list[dict[str, Any]]:
    provider_messages: list[dict[str, Any]] = []
    for row in rows:
        # Chat Completions accepts text content here.  Canonical blocks
        # are deliberately serialized at this adapter boundary so every
        # block (including UI-hidden Dataset blocks) reaches the provider.
        # Structured Tool Call/Result fields remain provider_payload and
        # are not flattened into this text fallback.
        if row.role == "tool":
            content = _tool_result_wire_content(row.tool_result_value)
        else:
            content = blocks_to_markdown(row.content_blocks) if row.content_blocks else row.content
        message: dict[str, Any] = {"role": row.role, "content": content}
        if row.role == "assistant":
            reasoning_content = row.provider_payload.get("reasoning_content")
            if isinstance(reasoning_content, str):
                message["reasoning_content"] = reasoning_content
            refusal = row.provider_payload.get("refusal")
            if isinstance(refusal, str):
                message["refusal"] = refusal
            tool_calls = row.provider_payload.get("tool_calls")
            if isinstance(tool_calls, list) and tool_calls:
                message["tool_calls"] = tool_calls
        if row.role == "tool":
            message["tool_call_id"] = row.provider_payload.get("tool_call_id", "")
        provider_messages.append(message)
    return provider_messages


def _tool_result_wire_content(value: Any) -> str:
    """Encode one direct canonical ToolResult for this OpenAI-compatible wire."""

    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
