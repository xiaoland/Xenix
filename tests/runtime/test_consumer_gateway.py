from __future__ import annotations

import json
from uuid import UUID, uuid4

import pytest

from tests.support.consumer_http import CHAT, EMBED, loopback, sample
from xenix.consumer import AccountSession, ConsumerSession
from xenix.consumer_api import models, operations
from xenix.consumer_gateway import ConsumerEmbeddingService, ConsumerEmbeddingSettings, ConsumerLLMService
from xenix.edition import AUTOMATIC_TITLES_OFF_FILE
from xenix.exceptions import ValidationError
from xenix.services.llm import ProviderMessage


def logged_in(url: str) -> ConsumerSession:
    session = ConsumerSession(url)
    session.active = AccountSession(models.MeResponse.model_validate(sample("GET /v1/me")), "z" * 43)
    return session


def stream(events):
    lines = []
    for event in events:
        if event.get("event"):
            lines.append("event: " + event["event"])
        data = event["data"]
        lines.append("data: " + (data if isinstance(data, str) else json.dumps(data)))
        lines.append("")
    return ("\n".join(lines) + "\n").encode()


def test_split_gateway_routes_inference_to_gateway_only():
    with loopback() as accounts, loopback() as gateway:
        session = ConsumerSession(accounts.url, gateway_url=gateway.url)
        profile = {**sample("GET /v1/me"), "gatewayAccess": {"jwt": "gateway-only", "expiresAt": 4102444800}}
        session.active = AccountSession(models.MeResponse.model_validate(profile), "z" * 43)
        gateway.respond("POST", CHAT, sample("POST " + CHAT, "json"))
        ConsumerLLMService(session).complete(messages=[ProviderMessage(role="user", content="hello")], tools=[])
        assert session.api_url == accounts.url
        assert not accounts.calls
        assert len(gateway.calls) == 1
        assert gateway.calls[0].headers["authorization"] == "Bearer gateway-only"


def test_account_offers_model_choices_without_an_effort_override():
    with loopback() as gateway:
        session = logged_in(gateway.url)
        session.active.account.chatModels = ["DeepSeek-V4.1-Flash", "Qwen4-Max", "glm-5.3-flash"]
        service = ConsumerLLMService(session)
        assert service.validate_fq_model_key("xenix-cloud/chat") == "xenix-cloud/DeepSeek-V4.1-Flash"
        assert service.default_fq_model_key() == "xenix-cloud/DeepSeek-V4.1-Flash"
        assert [m.label for m in service.model_options()] == session.active.account.chatModels
        assert [m.fq_model_key for m in service.model_options()] == [
            "xenix-cloud/DeepSeek-V4.1-Flash", "xenix-cloud/Qwen4-Max", "xenix-cloud/glm-5.3-flash"
        ]
        gateway.respond("POST", CHAT, sample("POST " + CHAT, "json"))
        service.complete(fq_model_key="xenix-cloud/Qwen4-Max", messages=[ProviderMessage(role="user", content="hello")], tools=[])
        assert gateway.calls[0].data["model"] == "Qwen4-Max"
        assert gateway.calls[0].data["reasoning_effort"] == "high"
        with pytest.raises(ValidationError):
            service.complete(fq_model_key="xenix-cloud/unlisted", messages=[], tools=[])
        assert len(gateway.calls) == 1


def test_automatic_title_uses_a_private_non_streaming_model():
    with loopback() as gateway:
        session = logged_in(gateway.url)
        session.active.account.title = True
        service = ConsumerLLMService(session)
        key = service.thread_title_fq_model_key()
        assert key == "xenix-cloud/title"
        assert key not in [m.fq_model_key for m in service.model_options()]
        gateway.respond("POST", CHAT, sample("POST " + CHAT, "json"))
        service.complete(fq_model_key=key, messages=[ProviderMessage(role="user", content="hello")], tools=[])
        body = gateway.calls[0].data
        assert body["model"] == "title"
        assert not body.get("stream")
        assert "reasoning_effort" not in body


def test_expired_gateway_credential_refreshes_once_without_replaying_a_post():
    with loopback() as accounts, loopback() as gateway:
        session = ConsumerSession(accounts.url, gateway_url=gateway.url)
        profile = {**sample("GET /v1/me"), "gatewayAccess": {"jwt": "expired", "expiresAt": 1}}
        session.active = AccountSession(models.MeResponse.model_validate(profile), "z" * 43)
        profile["gatewayAccess"] = {"jwt": "new-token", "expiresAt": 4102444800}
        accounts.respond("GET", "/v1/me", profile)
        for _ in range(2):
            gateway.respond("POST", CHAT, sample("POST " + CHAT, "json"))
            ConsumerLLMService(session).complete(messages=[ProviderMessage(role="user", content="ok")], tools=[])
        assert len(accounts.calls) == 1
        assert accounts.calls[0].headers["authorization"] == "Bearer " + "z" * 43
        assert [r.headers["authorization"] for r in gateway.calls] == ["Bearer new-token"] * 2


def test_packaged_gateway_rejects_env_override(monkeypatch):
    from types import SimpleNamespace

    from xenix import consumer

    monkeypatch.setenv(consumer.CONSUMER_GATEWAY_ENV, "https://wrong.example")
    monkeypatch.setattr(consumer, "import_module", lambda _: SimpleNamespace())
    assert consumer.consumer_gateway_url("https://api.example") == "https://api.example"
    monkeypatch.setattr(consumer, "import_module", lambda _: SimpleNamespace(CONSUMER_GATEWAY_URL="https://ai.example/"))
    assert consumer.consumer_gateway_url("https://api.example") == "https://ai.example"


def ask(service):
    return list(service.stream(messages=[ProviderMessage(role="user", content="private-text")], tools=[]))


def test_xenix_ai_names_new_conversations_until_the_user_turns_it_off(tmp_path):
    off = tmp_path / AUTOMATIC_TITLES_OFF_FILE
    chat = ConsumerLLMService(logged_in("http://127.0.0.1:9"), off)
    assert chat.thread_title_fq_model_key() == "xenix-cloud/chat"
    off.touch()
    assert chat.thread_title_fq_model_key() is None


def test_chat_request_mode_must_match_its_response_reader():
    body = {"model": "chat", "messages": [{"role": "user", "content": "hello"}]}
    request_id = str(uuid4())
    for payload in (body, {**body, "stream": False}):
        with pytest.raises(ValueError, match="stream=True"):
            operations.stream_chat_completions(x_request_id=request_id, body=payload)
    with pytest.raises(ValueError, match="stream_chat_completions"):
        operations.chat_completions(x_request_id=request_id, body={**body, "stream": True})


def test_unexpected_chat_fields_are_rejected_before_sending(monkeypatch):
    from xenix.services.llm import OpenAICompatibleChatProvider

    monkeypatch.setattr(
        OpenAICompatibleChatProvider, "_build_payload",
        lambda *args, **kwargs: {"model": "chat", "messages": [{"role": "user", "content": "private-text"}], "unknown": True},
    )
    with loopback() as backend, pytest.raises(ValidationError) as error:
        ask(ConsumerLLMService(logged_in(backend.url)))
    assert error.value.error_code == "invalid_request"
    assert "private-text" not in str(error.value)
    assert not backend.calls


def test_conversation_key_survives_reopening_and_scopes_both_chat_modes():
    from datetime import UTC, datetime, timedelta

    from xenix.services.llm.conversation_models import ConversationSnapshot, current_conversation_id
    from xenix.services.storage.models import ConversationThreadRow

    def snapshot(created):
        return ConversationSnapshot(thread=ConversationThreadRow(id=42, created_at=created))

    created = datetime.now(UTC)
    key = snapshot(created).usage_id
    assert key == snapshot(created.replace(tzinfo=None)).usage_id
    assert key != snapshot(created + timedelta(seconds=1)).usage_id
    with loopback() as backend:
        chat = ConsumerLLMService(logged_in(backend.url))
        backend.respond("POST", CHAT, stream(sample("POST " + CHAT, "stream")))
        backend.respond("POST", CHAT, sample("POST " + CHAT, "json"))
        with current_conversation_id.set(key):
            ask(chat)
            chat.complete(messages=[ProviderMessage(role="user", content="title")], tools=[])
        assert [call.headers["x-xenix-conversation-id"] for call in backend.calls] == [key, key]
        assert current_conversation_id.get() is None


def test_consumer_adapters_send_only_gateway_fields_and_use_distinct_ids():
    with loopback() as backend:
        session = logged_in(backend.url)
        chat = ConsumerLLMService(session)
        backend.respond("POST", CHAT, stream(sample("POST " + CHAT, "stream")))
        events = ask(chat)
        assert events[-1].response.tool_calls[0].tool_name == "inspect"
        assert events[-1].response.usage_payload["total_tokens"] == 4
        backend.respond("POST", CHAT, sample("POST " + CHAT, "json"))
        chat.complete(messages=[ProviderMessage(role="user", content="hello")], tools=[])
        backend.respond("POST", EMBED, sample("POST " + EMBED))
        embeddings = ConsumerEmbeddingService(ConsumerEmbeddingSettings(session))
        frozen = embeddings.freeze()
        assert frozen.embed_texts([" test "]).vectors == ((0.1, 0.2),)
        assert backend.calls[-1].data == {"model": "embedding", "input": ["test"]}
        assert backend.calls[0].headers["accept"] == "text/event-stream"
        assert backend.calls[1].headers["accept"] == "application/json"
        assert backend.calls[0].data["model"] == "chat"
        assert backend.calls[0].data["stream_options"] == {"include_usage": True}
        assert "stream" not in backend.calls[1].data
        assert len({UUID(call.headers["x-request-id"]) for call in backend.calls}) == 3
        assert all(call.headers["authorization"] == "Bearer " + "z" * 43 for call in backend.calls)
        session.active.account.embeddingProfile = "v2"
        assert frozen.profile != embeddings.configured_profile()
        session.clear()
        assert embeddings.freeze() is None
        with pytest.raises(ValidationError, match="Account"):
            frozen.embed_texts(["more"])
        with pytest.raises(ValidationError, match="Account"):
            ask(chat)


@pytest.mark.parametrize(("text", "expected"), [("", "Declined"), ("Summary", "Summary")])
def test_consumer_chat_history_preserves_refusal_without_leaking_provider_fields(text, expected):
    previous = ProviderMessage(role="assistant", content=text, provider_payload={"refusal": "Declined"})
    with loopback() as backend:
        backend.respond("POST", CHAT, sample("POST " + CHAT, "json"))
        chat = ConsumerLLMService(logged_in(backend.url))
        chat.complete(messages=[previous, ProviderMessage(role="user", content="Next")], tools=[])
        assert backend.calls[0].data["messages"][0] == {"role": "assistant", "content": expected}
        assert previous.provider_payload == {"refusal": "Declined"}


@pytest.mark.parametrize("case", ["stream_error", "truncated", "no_usage", "no_finish", "duplicate"])
def test_uncertain_result_is_queried_once_without_replaying_or_exposing_payload(monkeypatch, case):
    request_id = str(uuid4())
    monkeypatch.setattr("xenix.consumer_gateway.uuid4", lambda: request_id)
    with loopback() as backend:
        session = logged_in(backend.url)
        if case == "duplicate":
            backend.respond("POST", CHAT, sample("POST " + CHAT, "duplicate"), status=409)
        else:
            frames = sample("POST " + CHAT, "stream_error" if case == "stream_error" else "stream")
            if case == "truncated":
                frames.pop()
            elif case == "no_usage":
                frames.pop(-2)
            elif case == "no_finish":
                frames[-3]["data"]["choices"][0]["finish_reason"] = None
            backend.respond("POST", CHAT, stream(frames))
        result = sample("GET /v1/ai/requests/{requestId}", "settled") | {"requestId": request_id}
        backend.respond("GET", "/v1/ai/requests/" + request_id, result)
        with pytest.raises(ValidationError) as error:
            ask(ConsumerLLMService(session))
        assert error.value.error_details == {"request_id": request_id, "state": "settled", "charged": result["charged"]}
        assert request_id in str(error.value) and "private-text" not in str(error.value)
        assert [call.method for call in backend.calls] == ["POST", "GET"]


@pytest.mark.parametrize("case,status", [("insufficient_credits", 402), ("session_revoked", 401)])
def test_gateway_rejection_does_not_retry_or_clear_an_unrelated_session(case, status, caplog):
    with loopback() as backend:
        session = logged_in(backend.url)
        backend.respond("POST", CHAT, sample("POST " + CHAT, case), status=status)
        with pytest.raises(ValidationError) as error:
            ask(ConsumerLLMService(session))
        assert error.value.error_code == ("session_invalid" if status == 401 else "insufficient_credits")
        assert (session.active is None) == (status == 401)
        assert len(backend.calls) == 1
        assert backend.calls[0].headers["x-request-id"] in caplog.text
        assert f"status={status}" in caplog.text and error.value.error_code in caplog.text


def test_stop_leaves_the_socket_for_the_posix_reader_to_close():
    import socket
    import sys

    from xenix.consumer_gateway import ConsumerTurn

    if sys.platform == "win32":
        pytest.skip("Windows cancellation must close the handle to wake select")
    turn = ConsumerTurn(21)
    reader, peer = socket.socketpair()
    with reader, peer:
        turn.connection = reader
        reader.settimeout(2)
        turn.stop()
        assert reader.recv(1) == b""
        assert reader.fileno() >= 0


def test_stop_interrupts_only_this_chat_and_looks_up_the_same_request(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from time import monotonic, sleep

    from xenix.consumer_gateway import ConsumerTurn
    from xenix.services.llm import ThreadPausedError

    request_id = str(uuid4())
    monkeypatch.setattr("xenix.consumer_gateway.uuid4", lambda: request_id)
    with loopback() as backend, ThreadPoolExecutor(1) as executor:
        service = ConsumerLLMService(logged_in(backend.url))
        turn = ConsumerTurn(21)
        release = Event()
        backend.respond("POST", CHAT, stream(sample("POST " + CHAT, "stream")), wait=release)
        result = sample("GET /v1/ai/requests/{requestId}", "settled") | {"requestId": request_id}
        backend.respond("GET", "/v1/ai/requests/" + request_id, result)

        def dispatch():
            with turn.bind():
                ask(service)

        running = executor.submit(dispatch)
        try:
            deadline = monotonic() + 3
            while not backend.calls and monotonic() < deadline:
                sleep(0.01)
            assert backend.calls[0].headers["x-request-id"] == turn.request_id
            turn.stop()
            with pytest.raises(ThreadPausedError):
                running.result(timeout=2)
            assert backend.calls[-1].path == "/v1/ai/requests/" + request_id
        finally:
            release.set()
        with turn.bind(), pytest.raises(ThreadPausedError):
            ask(service)
        assert len(backend.calls) == 2


def test_embedding_task_failure_reports_only_a_safe_action_and_request_id():
    from xenix.services.embedding_service import ManagedEmbeddingError
    from xenix.services.knowledge_index_service import _safe_task_failure

    with loopback() as backend:
        failure = sample("POST " + EMBED, "insufficient_credits")
        failure["error"]["message"] = "private-provider-response"
        backend.respond("POST", EMBED, failure, status=402)
        service = ConsumerEmbeddingService(ConsumerEmbeddingSettings(logged_in(backend.url)))
        with pytest.raises(ManagedEmbeddingError) as error:
            service.embed_texts(["private-input"])
        code, message = _safe_task_failure(error.value)
        assert code == "insufficient_credits" and backend.calls[0].headers["x-request-id"] in message
        assert "private" not in message and "z" * 43 not in message


def test_windows_store_uses_deployment_scoped_generic_credentials_in_memory(monkeypatch):
    win32cred = pytest.importorskip("win32ctypes.pywin32.win32cred")
    from win32ctypes.core import _authentication
    from win32ctypes.pywin32 import pywintypes

    from xenix.consumer_credentials import Credential, WindowsCredentials

    records = {}

    def write(data):
        # Exercise the package's binary conversion, replacing every Windows store call.
        records[data["TargetName"]] = _authentication.credential2dict(_authentication.CREDENTIAL.fromdict(data, 0))

    def read(target, kind):
        assert kind == win32cred.CRED_TYPE_GENERIC
        if target not in records:
            raise pywintypes.error(1168)
        return records[target]

    monkeypatch.setattr(win32cred, "CredRead", read)
    monkeypatch.setattr(win32cred, "CredWrite", write)
    monkeypatch.setattr(win32cred, "CredDelete", lambda target, kind: records.pop(target, None))
    store = WindowsCredentials("http://127.0.0.1:8788")
    assert store.read() is None
    value = Credential(str(uuid4()), "x" * 43)
    store.write(value)
    assert value.token not in repr(value) and store.read() == value
    assert WindowsCredentials("http://127.0.0.1:8789").read() is None
    store.clear()
    assert not records
