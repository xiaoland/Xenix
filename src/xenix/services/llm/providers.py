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
    max_output_tokens: int | None = None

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
        yield from openai_codec.parse_chat_stream(self._post_stream(payload))

    def _build_messages(self, rows: list[ProviderMessage]) -> list[dict[str, Any]]:
        """Gateway adapters may specialize the wire representation of assistant refusals."""
        return openai_codec.build_messages(rows)

    def _build_payload(
        self,
        messages: list[ProviderMessage],
        tools: list[_ToolDefinition],
        *,
        stream: bool,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": self._build_messages(messages),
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
        if self.max_output_tokens is not None:
            payload["max_completion_tokens"] = self.max_output_tokens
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
