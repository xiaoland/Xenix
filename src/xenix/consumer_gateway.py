"""Xenix AI protocol adapters. Keep the general OpenAI-compatible dialect unchanged."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from hashlib import sha256
from pathlib import Path
from http.client import HTTPConnection, HTTPException, HTTPResponse, HTTPSConnection
from socket import SHUT_RDWR, socket
from socket import close as close_socket
import sys
from time import monotonic, time
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import TypeAdapter
from PySide6.QtCore import QCoreApplication

from .build_info import APP_VERSION
from .consumer import ConsumerSession, error_code, response_error
from .consumer_api import inputs, models
from .consumer_api import operations as api
from .exceptions import ValidationError
from .observability import inject_context
from .services.ai_providers import AIModelOption, AIProviderConfig, ModelDisplay
from .services.llm.conversation_models import current_conversation_id
from .services.embedding_protocol import parse_embeddings_response
from .services.embedding_service import (
    MAX_EMBEDDING_DIMENSIONS,
    EmbeddingSettings,
    ManagedEmbeddingError,
    OpenAICompatibleEmbeddingService,
)
from .services.llm import (
    LLMService,
    LLMSettings,
    OpenAICompatibleChatProvider,
    ProviderMessage,
    ThreadPausedError,
)
from .services.ml.worker_settings import MLWorkerSettings, MLWorkerSettingsService

MODEL_NAME = "Xenix AI"
_NETWORK_ERRORS = (OSError, HTTPException)
_CHAT_REQUEST = TypeAdapter(inputs.ChatRequest)


def _chat_request(payload: dict[str, Any]) -> inputs.ChatRequest:
    # The shared provider builds dynamic payloads. Check them before a billable POST.
    try:
        return _CHAT_REQUEST.validate_python(payload, strict=True)
    except ValueError:
        # Pydantic errors can include the original conversation.
        raise ValidationError(gateway_message("invalid_request"), error_code="invalid_request", retryable=False) from None


class LocalWorkers(MLWorkerSettingsService):
    def load(self) -> MLWorkerSettings:
        return MLWorkerSettings()


class ConsumerConversationSettings:
    def __init__(self, session: ConsumerSession, titles_off: Path | None = None) -> None:
        self.session = session
        self._titles_off = titles_off

    def load(self) -> LLMSettings:
        # Xenix AI names new conversations unless the user turned it off; then the first message names them.
        titles = self._titles_off is None or not self._titles_off.exists()
        window = self.session.active.account.chatContextWindow if self.session.active else None
        offered = self.session.active.account.chatModels if self.session.active else None
        models: list[str] = list(offered) if offered else ["chat"]
        default = f"xenix-cloud/{models[0]}"
        return LLMSettings(
            providers=[
                AIProviderConfig(
                    key="xenix-cloud",
                    display_name=MODEL_NAME,
                    base_url=self.session.gateway_url,
                    models=models,
                    context_windows={model: window for model in models} if window else {},
                )
            ],
            default_fq_model_key=default,
            thread_title_fq_model_key=default if titles else "",
            retry_attempts=1,
        )


class ConsumerEmbeddingSettings:
    def __init__(self, session: ConsumerSession) -> None:
        self.session = session

    def load(self) -> EmbeddingSettings:
        active = self.session.active
        if active is None:
            return EmbeddingSettings()
        dimensions = active.account.embeddingDimensions
        profile = active.account.embeddingProfile
        if not profile or not dimensions or dimensions > MAX_EMBEDDING_DIMENSIONS:
            return EmbeddingSettings()
        # The compatibility ID is opaque. Avoid normalizing it as a display name.
        return EmbeddingSettings(
            enabled=True,
            provider_key=f"xenix-cloud-{sha256(profile.encode()).hexdigest()}",
            base_url=self.session.gateway_url,
            api_key=active.token,
            model="embedding",
            dimensions=dimensions,
        )


def gateway_message(code: str) -> str:
    return {
        "session_invalid": QCoreApplication.translate("ConsumerAI", "Sign in from Account to use Xenix AI."),
        "insufficient_credits": QCoreApplication.translate(
            "ConsumerAI", "Not enough credits. Open Account to check your balance or buy credits."
        ),
        "offline": QCoreApplication.translate("ConsumerAI", "Check your connection and try again."),
        "rate_limited": QCoreApplication.translate("ConsumerAI", "Too many requests. Try again shortly."),
        "request_too_large": QCoreApplication.translate("ConsumerAI", "The request is too large. Try less content."),
        "interrupted": QCoreApplication.translate(
            "ConsumerAI", "Xenix AI was interrupted. Check Usage in Account before trying again."
        ),
    }.get(code, QCoreApplication.translate("ConsumerAI", "Xenix AI is unavailable. Try again later."))


class ConsumerTurn:
    """Only interrupt the hosted chat socket belonging to this submission, never a local tool."""

    def __init__(self, thread_id: int) -> None:
        self.thread_id = thread_id
        self.trace_id = str(uuid4())
        self.stopped = False
        self.connection: socket | None = None
        self.request_id = ""

    @contextmanager
    def bind(self) -> Iterator[None]:
        with _turn.set(self):
            yield

    def stop(self) -> None:
        self.stopped = True
        if connection := self.connection:
            with suppress(OSError):
                connection.shutdown(SHUT_RDWR)
            # On macOS, closing the descriptor here can strand the reader in poll.
            # Let its HTTPConnection close after shutdown wakes it. On Windows
            # shutdown alone leaves select waiting and makefile retains the handle.
            if sys.platform == "win32":
                with suppress(OSError):
                    close_socket(connection.detach())


_turn: ContextVar[ConsumerTurn | None] = ContextVar("consumer_turn", default=None)


LOGGER = logging.getLogger(__name__)


class _Gateway:
    def __init__(self, session: ConsumerSession, token: str) -> None:
        self.session = session
        self.token = token
        self.origin = urlsplit(session.gateway_url)

    def _access_token(self) -> str:
        if self.session.gateway_url == self.session.api_url:
            return self.token
        active = self.session.active
        if active is None or active.token != self.token:
            raise ValueError("Signed out")
        with active.gateway.lock:
            access = active.gateway.refreshed or active.account.gatewayAccess
            if access and access.expiresAt > time() + 30:
                return access.jwt
            # Refresh before sending any inference body. Never replay an accepted model request.
            origin = urlsplit(self.session.api_url)
            connection = HTTPSConnection if origin.scheme == "https" else HTTPConnection
            client = connection(origin.netloc, timeout=6)
            try:
                query = api.get_me()
                client.request(query.method, origin.path + query.path, headers={
                    "Authorization": "Bearer " + self.token, "X-Xenix-Device": self.session.device,
                })
                with client.getresponse() as response:
                    if response.status == 401:
                        self.session.invalidated.emit(self.token)
                    profile = query.parse(response.status, response.read(65536))
            finally:
                client.close()
            access = profile.gatewayAccess
            if self.session.active is not active or not access or access.expiresAt <= time() or profile.id != active.account.id:
                raise ValueError("Missing gateway access")
            active.gateway.refreshed = access
            return access.jwt

    @contextmanager
    def _open(
        self,
        operation: api.Request[Any] | api.EventStream[Any],
        *,
        timeout: int,
        turn: ConsumerTurn | None = None,
    ) -> Iterator[HTTPResponse]:
        access = self._access_token()
        connection = HTTPSConnection if self.origin.scheme == "https" else HTTPConnection
        client = connection(self.origin.netloc, timeout=timeout)
        try:
            connecting = monotonic()
            if turn:
                client.connect()
                turn.connection = client.sock
                if turn.stopped:
                    raise ThreadPausedError(turn.thread_id)
            client.request(
                operation.method,
                self.origin.path + operation.path,
                operation.body,
                {
                    **operation.headers,
                    **inject_context({}),
                    **({
                        "X-Xenix-Turn-ID": turn.trace_id,
                        "X-Xenix-Version": APP_VERSION,
                        "X-Xenix-Connect-Ms": str(round((monotonic() - connecting) * 1000)),
                    } if turn else {}),
                    "Content-Type": "application/json",
                    "Accept": operation.accept,
                    "Authorization": "Bearer " + access,
                },
            )
            with client.getresponse() as response:
                yield response
        finally:
            if turn:
                turn.connection = None
            client.close()

    def _lookup(self, request_id: str) -> models.AiRequestResponse | None:
        query = api.get_ai_request(request_id=request_id)
        try:
            with self._open(query, timeout=4) as response:
                if response.status == 401:
                    self.session.invalidated.emit(self.token)
                result = query.parse(response.status, response.read())
                if result.requestId != request_id:
                    raise ValueError(f"Unexpected receipt for {result.requestId}")
                return result
        except (*_NETWORK_ERRORS, ValueError) as exc:
            LOGGER.warning("Gateway receipt request=%s failed: %s", request_id,
                           response_error(exc) if isinstance(exc, ValueError) else repr(exc))
            return None

    @contextmanager
    def attempt(
        self,
        operation: api.Request[Any] | api.EventStream[Any],
        request_id: str,
        *,
        embedding: bool = False,
    ) -> Iterator[HTTPResponse]:
        failure = ManagedEmbeddingError if embedding else ValidationError
        turn = None if embedding else _turn.get()
        if turn:
            if turn.stopped:
                raise ThreadPausedError(turn.thread_id)
            turn.request_id = request_id
        self._require_session(failure)
        code = "interrupted"
        started = monotonic()
        status = None
        reason: object = "Unexpected X-Request-ID"
        try:
            with self._open(operation, timeout=620, turn=turn) as response:
                status = response.status
                if status != 200:
                    data = response.read(65536)
                    code = error_code(status, data)
                    reason = data.decode(errors="replace")
                elif response.getheader("X-Request-ID") == request_id:
                    yield response
                    if not (turn and turn.stopped):
                        self._require_session(failure)
                        return
        except _NETWORK_ERRORS as exc:
            code, reason = "offline", repr(exc)
        except ValueError as exc:
            reason = response_error(exc)

        if not (turn and turn.stopped):
            LOGGER.warning(
                "Gateway %s status=%s request=%s turn=%s elapsed_ms=%d code=%s reason=%s",
                operation.path, status, request_id, turn.trace_id if turn else None,
                round((monotonic() - started) * 1000), code, reason,
            )
        code, details = self._resolve_failure(code, request_id)
        if turn and turn.stopped:
            raise ThreadPausedError(turn.thread_id)
        raise failure(f"{gateway_message(code)}\n{request_id}", error_code=code, error_details=details, retryable=False)

    def _require_session(self, failure: type[ValidationError]) -> None:
        active = self.session.active
        if active is None or self.token != active.token:
            raise failure(gateway_message("session_invalid"), error_code="session_invalid")

    def _resolve_failure(self, code: str, request_id: str) -> tuple[str, dict[str, Any]]:
        details: dict[str, Any] = {"request_id": request_id}
        if code == "session_invalid":
            self.session.invalidated.emit(self.token)
        elif (
            self.session.active
            and self.session.active.token == self.token
            and code
            in {
                "request_already_accepted",
                "offline",
                "interrupted",
                "model_failed",
                "service_unavailable",
            }
        ):
            # Never replay a possibly billed POST. Even a settled request cannot recover the answer.
            result = self._lookup(request_id)
            if result is not None:
                code = "interrupted"
                details.update(state=result.state, charged=result.charged)
        return code, details


class ConsumerLLMService(LLMService):
    def __init__(self, session: ConsumerSession, titles_off: Path | None = None) -> None:
        super().__init__(ConsumerConversationSettings(session, titles_off))
        self.session = session

    def model_options(self) -> list[AIModelOption]:
        options = super().model_options()
        active = self.session.active
        choices = active.account.chatModelOptions if active else None
        by_label = {choice.label: choice for choice in choices or ()}
        rank = {label: index for index, label in enumerate(by_label)}
        for option in options:
            option.label = MODEL_NAME if option.model_key == "chat" else option.model_key
            if detail := by_label.get(option.model_key):
                option.display = ModelDisplay(
                    price_level=detail.priceLevel, description=detail.description, icon=detail.icon,
                )
        return sorted(options, key=lambda item: rank.get(item.model_key, len(rank)))

    def validate_fq_model_key(self, fq_model_key: str) -> str:
        # A send begun before sign-in may still carry the generic model alias.
        if fq_model_key.strip() == "xenix-cloud/chat":
            return self.default_fq_model_key()
        return super().validate_fq_model_key(fq_model_key)

    def thread_title_fq_model_key(self) -> str | None:
        configured = super().thread_title_fq_model_key()
        active = self.session.active
        if configured and active and active.account.title:
            return "xenix-cloud/title"
        return configured

    def _build_provider_from_settings(
        self,
        settings: LLMSettings,
        fq_model_key: str | None = None,
    ) -> OpenAICompatibleChatProvider:
        active = self.session.active
        if active is None:
            raise ValidationError(gateway_message("session_invalid"), error_code="session_invalid")
        if not active.account.chat:
            raise ValidationError(gateway_message("model_unavailable"), error_code="model_unavailable")
        key = fq_model_key or settings.default_fq_model_key
        if key == "xenix-cloud/title" and active.account.title:
            return _ConsumerChat(self.session, active.token, "title")
        if key == "xenix-cloud/chat":
            key = settings.default_fq_model_key
        model = key.removeprefix("xenix-cloud/")
        available = tuple(active.account.chatModels or ()) or ("chat",)
        if key != f"xenix-cloud/{model}" or model not in available:
            raise ValidationError(gateway_message("model_unavailable"), error_code="model_unavailable")
        return _ConsumerChat(self.session, active.token, model)


class _ConsumerChat(OpenAICompatibleChatProvider):
    def __init__(self, session: ConsumerSession, token: str, model: str = "chat") -> None:
        super().__init__(provider_key="xenix-cloud", base_url=session.gateway_url, api_key=token, model=model)
        self._gateway = _Gateway(session, token)

    def _build_messages(self, rows: list[ProviderMessage]) -> list[dict[str, Any]]:
        messages = super()._build_messages(rows)
        for message in messages:
            refusal = message.pop("refusal", None)
            if refusal and not message["content"]:
                message["content"] = refusal
        return messages

    def _post_json(self, payload: dict[str, Any]) -> dict[str, Any]:
        request_id = str(uuid4())
        if payload["model"] == "title":
            payload = {**payload, "stream": False}
            payload.pop("reasoning_effort", None)
        else:
            payload = {**payload, "reasoning_effort": "high"}
        operation = api.chat_completions(
            x_request_id=request_id, x_xenix_conversation_id=current_conversation_id.get(), body=_chat_request(payload),
        )
        with self._gateway.attempt(operation, request_id) as response:
            return operation.parse(response.status, response.read()).model_dump(exclude_none=True)

    def _post_stream(self, payload: dict[str, Any]) -> Iterator[dict[str, Any]]:
        request_id = str(uuid4())
        operation = api.stream_chat_completions(
            x_request_id=request_id, x_xenix_conversation_id=current_conversation_id.get(),
            body=_chat_request({**payload, "reasoning_effort": "high"}),
        )
        with self._gateway.attempt(operation, request_id) as response:
            yield from _metered_chunks(response)


def _event_data(response: HTTPResponse) -> Iterator[bytes]:
    """Reassemble multi-line SSE frames before interpreting gateway data."""
    event = b""
    data = []
    for line in response:
        line = line.rstrip(b"\r\n")
        if line.startswith(b"event:"):
            event = line[6:].strip()
        elif line.startswith(b"data:"):
            data.append(line[5:].lstrip())
        elif not line and data:
            if event == b"error":
                problem = models.ErrorResponse.model_validate_json(b"\n".join(data))
                raise ValueError(f"Interrupted stream: {problem.type} ({problem.status}) {problem.title}")
            yield b"\n".join(data)
            data.clear()
            event = b""


def _metered_chunks(response: HTTPResponse) -> Iterator[dict[str, Any]]:
    """Accept completion followed by exactly one usage frame and the terminator."""
    finished = False
    metered = False
    for frame in _event_data(response):
        if frame == b"[DONE]":
            if not (finished and metered):
                raise ValueError("Incomplete gateway response")
            return
        chunk = models.ChatChunk.model_validate_json(frame, strict=True)
        if chunk.choices:
            if finished or chunk.usage:
                raise ValueError("Invalid choice after completion")
            finished = chunk.choices[0].finish_reason is not None
        if chunk.usage:
            if not finished or metered:
                raise ValueError("Unexpected usage frame")
            metered = True
        yield chunk.model_dump(exclude_none=True)
    raise ValueError("Missing stream terminator")


class ConsumerEmbeddingService(OpenAICompatibleEmbeddingService):
    def __init__(self, settings: ConsumerEmbeddingSettings) -> None:
        super().__init__(settings)
        self.session = settings.session

    def _embed_batch(
        self,
        settings: EmbeddingSettings,
        texts: list[str],
        *,
        expected_dimensions: int | None,
    ) -> list[tuple[float, ...]]:
        request_id = str(uuid4())
        operation = api.embeddings(x_request_id=request_id, body={"model": "embedding", "input": texts})
        gateway = _Gateway(self.session, settings.api_key)
        with gateway.attempt(operation, request_id, embedding=True) as response:
            result = operation.parse(response.status, response.read(32 * 1024 * 1024 + 1))
            return parse_embeddings_response(
                result.model_dump(),
                expected_count=len(texts),
                expected_dimensions=expected_dimensions,
            )
