from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any
from urllib import error, request

from ...exceptions import ValidationError
from . import openai_codec
from .provider_protocol import AgentProvider as AgentProvider
from .provider_protocol import LLMRequestMetadata as LLMRequestMetadata
from .provider_protocol import LLMRetryEvent as LLMRetryEvent
from .provider_protocol import ProviderMessage as ProviderMessage
from .provider_protocol import ProviderResponse as ProviderResponse
from .provider_protocol import ProviderStreamEvent as ProviderStreamEvent
from .provider_protocol import ProviderToolCall as ProviderToolCall
from .tool_protocol import (
    AgentToolSpec as _ToolDefinition,
)


class ScriptedAgentProvider:
    def __init__(self, responses: list[ProviderResponse]) -> None:
        self._responses = list(responses)

    def complete(
        self,
        messages: list[ProviderMessage],
        tools: list[_ToolDefinition],
    ) -> ProviderResponse:
        if not self._responses:
            raise ValidationError("Scripted provider has no responses left.")
        return self._responses.pop(0)


class OpenAICompatibleChatProvider:
    def __init__(
        self,
        *,
        provider_key: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout_seconds: int = 120,
        streaming_enabled: bool = True,
    ) -> None:
        self._provider_key = (provider_key or "openai").strip() or "openai"
        self._base_url = (base_url or "https://api.openai.com").rstrip("/").removesuffix("/v1")
        self._api_key = api_key or ""
        self._model = model or "gpt-4o-mini"
        self._timeout_seconds = timeout_seconds
        self._streaming_enabled = streaming_enabled

    @property
    def provider_key(self) -> str:
        return self._provider_key

    @property
    def model(self) -> str:
        return self._model

    def complete(
        self,
        messages: list[ProviderMessage],
        tools: list[_ToolDefinition],
    ) -> ProviderResponse:
        if not self._api_key:
            raise ValidationError("LLM API key is required for the OpenAI-compatible provider.")

        payload = self._build_payload(
            messages,
            tools,
            stream=False,
        )
        raw = self._post_json(payload)
        return openai_codec.parse_chat_completion(raw)

    def stream(
        self,
        messages: list[ProviderMessage],
        tools: list[_ToolDefinition],
    ) -> Iterator[ProviderStreamEvent]:
        if not self._streaming_enabled:
            yield ProviderStreamEvent(response=self.complete(messages, tools))
            return
        if not self._api_key:
            raise ValidationError("LLM API key is required for the OpenAI-compatible provider.")

        payload = self._build_payload(
            messages,
            tools,
            stream=True,
        )
        text_parts: list[str] = []
        reasoning_parts: list[str] = []
        refusal_parts: list[str] = []
        raw_chunks: list[dict[str, Any]] = []
        tool_call_accumulator: dict[int, dict[str, Any]] = {}
        seen_choice = False
        usage_payload: dict[str, Any] | None = None
        for chunk in self._post_stream(payload):
            if not isinstance(chunk, dict):
                raise ValidationError("LLM provider stream chunk must be an object.")
            raw_chunks.append(chunk)
            chunk_usage = openai_codec.normalize_usage_payload(chunk.get("usage"))
            if chunk_usage is not None:
                usage_payload = chunk_usage
            choices = chunk.get("choices")
            if choices is None:
                choices = []
            if not isinstance(choices, list):
                raise ValidationError("LLM provider stream choices must be an array.")
            if not choices:
                # OpenAI's include_usage terminal chunk has no choices.  It is
                # valid only after at least one selected choice was observed.
                if not seen_choice:
                    continue
                continue
            if len(choices) != 1:
                raise ValidationError("LLM provider stream must contain exactly one choice.")
            choice = choices[0]
            if not isinstance(choice, dict):
                raise ValidationError("LLM provider stream choice must be an object.")
            seen_choice = True
            delta = choice.get("delta")
            if not isinstance(delta, dict):
                raise ValidationError("LLM provider stream delta must be an object.")
            content = openai_codec.optional_text(delta, "content")
            reasoning = openai_codec.optional_text(delta, "reasoning_content")
            refusal = openai_codec.optional_text(delta, "refusal")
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
                openai_codec.accumulate_tool_call_deltas(tool_call_accumulator, tool_call_deltas)
                yield ProviderStreamEvent(tool_call_delta=True, raw_payload=chunk)

        text = "".join(text_parts)
        reasoning = "".join(reasoning_parts)
        refusal = "".join(refusal_parts)
        raw_message: dict[str, Any] = {
            "content": text or None,
            "reasoning_content": reasoning or None,
            "refusal": refusal or None,
            "tool_calls": openai_codec.stream_tool_calls(tool_call_accumulator),
        }
        normalized = openai_codec.parse_chat_completion(
            {"choices": [{"message": raw_message}]},
        )
        yield ProviderStreamEvent(
            response=normalized.model_copy(
                update={
                    "usage_payload": usage_payload,
                    "raw_payload": {"chunks": raw_chunks},
                }
            )
        )

    def _build_payload(
        self,
        messages: list[ProviderMessage],
        tools: list[_ToolDefinition],
        *,
        stream: bool,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": openai_codec.build_messages(messages),
        }
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.provider_name,
                        "description": tool.description,
                        "parameters": tool.parameters_schema,
                    },
                }
                for tool in tools
            ]
            payload["tool_choice"] = "auto"
        if stream:
            payload["stream"] = True
            payload["stream_options"] = {"include_usage": True}
        return payload

    def _post_json(self, payload: dict[str, Any]) -> object:
        endpoint = f"{self._base_url}/v1/chat/completions"
        http_request = request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with request.urlopen(http_request, timeout=self._timeout_seconds) as response:
                try:
                    return json.loads(response.read().decode("utf-8"))
                except json.JSONDecodeError as exc:
                    raise ValidationError(
                        "LLM provider returned invalid JSON.",
                        error_code="llm_response_invalid_json",
                        retryable=True,
                    ) from exc
        except error.HTTPError as exc:
            raise self._http_error(endpoint, exc) from exc
        except (error.URLError, TimeoutError, OSError) as exc:
            raise ValidationError(
                f"LLM provider request failed at {endpoint}: {exc}.",
                error_code="llm_provider_network_error",
                retryable=True,
            ) from exc

    def _post_stream(self, payload: dict[str, Any]) -> Iterator[object]:
        endpoint = f"{self._base_url}/v1/chat/completions"
        http_request = request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            },
            method="POST",
        )
        try:
            with request.urlopen(http_request, timeout=self._timeout_seconds) as response:
                for raw_line in response:
                    line = raw_line.decode("utf-8").strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data = line.removeprefix("data:").strip()
                    if data == "[DONE]":
                        break
                    try:
                        yield json.loads(data)
                    except json.JSONDecodeError as exc:
                        raise ValidationError(
                            "LLM provider stream returned invalid JSON.",
                            error_code="llm_stream_invalid_json",
                            retryable=True,
                        ) from exc
        except error.HTTPError as exc:
            raise self._http_error(endpoint, exc) from exc
        except (error.URLError, TimeoutError, OSError) as exc:
            raise ValidationError(
                f"LLM provider stream failed at {endpoint}: {exc}.",
                error_code="llm_provider_network_error",
                retryable=True,
            ) from exc

    def _http_error(self, endpoint: str, exc: error.HTTPError) -> ValidationError:
        retryable = exc.code >= 500 or exc.code in {408, 409, 425, 429}
        return ValidationError(
            self._format_http_error(endpoint, exc),
            error_code=f"llm_provider_http_{exc.code}",
            retryable=retryable,
        )

    def _format_http_error(self, endpoint: str, exc: error.HTTPError) -> str:
        body = exc.read().decode("utf-8", errors="replace")
        provider_message = self._extract_provider_error_message(body)
        detail = f": {provider_message}" if provider_message else ""
        return f"LLM provider request failed with HTTP {exc.code} at {endpoint}{detail}."

    def _extract_provider_error_message(self, body: str) -> str:
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            return body.strip()
        provider_error = payload.get("error")
        if isinstance(provider_error, dict):
            message = provider_error.get("message")
            code = provider_error.get("code")
            if message and code:
                return f"{message} ({code})"
            if message:
                return str(message)
        return body.strip()


def extract_reasoning_content(raw_payload: dict[str, Any]) -> str | None:
    choices = raw_payload.get("choices")
    if isinstance(choices, list):
        parts = [
            str(reasoning_content)
            for choice in choices
            if isinstance(choice, dict)
            for message in [choice.get("message")]
            if isinstance(message, dict)
            for reasoning_content in [message.get("reasoning_content")]
            if isinstance(reasoning_content, str)
        ]
        if parts:
            return "".join(parts)

    chunks = raw_payload.get("chunks")
    if not isinstance(chunks, list):
        return None

    parts = [
        str(reasoning_content)
        for chunk in chunks
        if isinstance(chunk, dict)
        for choice in chunk.get("choices") or []
        if isinstance(choice, dict)
        for delta in [choice.get("delta")]
        if isinstance(delta, dict)
        for reasoning_content in [delta.get("reasoning_content")]
        if isinstance(reasoning_content, str)
    ]
    if parts:
        return "".join(parts)
    return None
