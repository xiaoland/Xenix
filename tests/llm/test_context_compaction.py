from types import SimpleNamespace

import pytest
from pydantic import BaseModel, ConfigDict

from xenix.consumer_gateway import ConsumerLLMService, _chat_request, _ConsumerChat
from xenix.exceptions import ValidationError
from xenix.services.agent.chat_projection import ChatProjection
from xenix.services.ai_providers import AIProviderConfig
from xenix.services.llm import (
    AgentToolRegistry,
    AppendUserMessageInput,
    LLMConversationService,
    ProviderResponse,
    ProviderToolCall,
    ToolSuccess,
    openai_codec,
)
from xenix.services.llm.compaction import is_context_length_error, reserve_tokens, should_compact
from xenix.services.llm.conversation_models import UserMessageReplacement
from xenix.services.llm.providers import OpenAICompatibleChatProvider
from xenix.services.llm.service import FrozenLLMSettingsSource, LLMService, LLMSettings
from xenix.services.llm.tool_protocol import AgentTool

NOTE = "Earlier messages were summarized to keep this analysis going"
WINDOW = 4_000  # Reserve 1,000, so an occupancy above 3,000 compacts.


class NoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _reply(text: str, occupancy: int | None = None, *, truncated: bool = False) -> ProviderResponse:
    return ProviderResponse(
        assistant_content_blocks=[{"type": "markdown", "text": text}], usage_payload=_usage(occupancy),
        truncated=truncated,
    )


def _usage(occupancy: int | None):
    return None if occupancy is None else {"input_tokens": occupancy - 100, "output_tokens": 100}


def _llm(window: int | None = WINDOW) -> LLMService:
    windows = {"m": window} if window else {}
    provider = AIProviderConfig(key="p", api_key="key", models=["m"], context_windows=windows)
    return LLMService(FrozenLLMSettingsSource(LLMSettings(providers=[provider], default_fq_model_key="p/m")))


class Model:
    """Answers summary requests (no tools, two messages) apart from turn requests."""

    def __init__(self, *turns) -> None:
        self.turns = list(turns)
        self.summaries: list = []
        self.requests: list = []
        self.truncated = False

    def complete(self, messages, tools):
        if messages[0].content.startswith("You write a working summary"):
            self.summaries.append(messages)
            return _reply(f"SUMMARY-{len(self.summaries)}", truncated=self.truncated)
        self.requests.append(messages)
        turn = self.turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        return turn


def _service(storage, window: int | None = WINDOW):
    registry = AgentToolRegistry()
    registry.register(AgentTool(
        name="test.read", provider_name="test_read", description="Read", input_model=NoInput,
        implementation=lambda _input, _context: ToolSuccess(value="row " * 500),
    ))
    return LLMConversationService(
        session_factory=storage.session_factory, tool_registry=registry, llm_service=_llm(window),
    )


def _say(service, thread_id, key, text):
    messages = service.get_thread_snapshot(thread_id).messages
    return service.append_user_message(
        AppendUserMessageInput(
            thread_id=thread_id, client_submission_id=key, content_blocks=[{"type": "text", "text": text}],
        ),
        expected_frontier_id=messages[-1].id if messages else None,
    )


def _turn(service, snapshot, provider):
    events = list(service.sample_existing_frontier_stream(
        thread_id=snapshot.thread.id, expected_frontier_id=snapshot.messages[-1].id, provider=provider,
    ))
    return events, service.settle_sampling(events[-1].pending_message_id)


def test_reported_occupancy_compacts_once_and_reuses_the_stored_summary(storage) -> None:
    service = _service(storage)
    thread_id = service.create_thread().thread.id
    model = Model(_reply("old " * 2_000, 3_500), _reply("second"), _reply("third"))
    _events, snapshot = _turn(service, _say(service, thread_id, "1", "first question"), model)
    assert not model.summaries

    events, snapshot = _turn(service, _say(service, thread_id, "2", "second question"), model)
    assert len(model.summaries) == 1
    assert "first question" in model.summaries[0][1].content
    # The summary input fits the window beside the room reserved for the summary.
    assert sum(len(row.content.encode()) for row in model.summaries[0]) <= 2 * (WINDOW - reserve_tokens(WINDOW))
    assert [event.kind for event in events[:-1]] == ["sampling_started", "compacted"]
    sent = model.requests[-1]
    assert [row.role for row in sent] == ["system", "user", "user"]
    assert "SUMMARY-1" in sent[1].content
    # The timeline keeps every message and marks the point after the question that triggered it.
    assert len(snapshot.messages) == 4
    notes = ChatProjection(service, None).events(snapshot)
    assert [event.summary == NOTE for event in notes] == [False, False, False, True, False]

    # "second" reported nothing, and what was reported before the summary no longer counts.
    _turn(service, _say(service, thread_id, "3", "third question"), model)
    assert len(model.summaries) == 1
    assert model.requests[-1][:2] == sent[:2]
    assert service.get_thread_snapshot(thread_id).compactions[0].summary == "SUMMARY-1"


def test_tool_loop_cut_keeps_calls_with_results_and_the_latest_question(storage) -> None:
    call = ProviderResponse(tool_calls=[
        ProviderToolCall(provider_call_id=key, tool_name="test.read", provider_name="test_read", arguments={})
        for key in ("a", "b")
    ], usage_payload=_usage(3_600))
    service = _service(storage)
    thread_id = service.create_thread().thread.id
    model = Model(call, call, call, _reply("done"))
    snapshot = _say(service, thread_id, "1", "read the file")
    for _ in range(4):
        _events, snapshot = _turn(service, snapshot, model)
    assert model.summaries
    for sent in model.requests:
        called = [item["id"] for row in sent for item in row.provider_payload.get("tool_calls", [])]
        answered = [row.provider_payload["tool_call_id"] for row in sent if row.role == "tool"]
        assert called == answered
        assert any(block.text == "read the file" for row in sent for block in row.content_blocks)


def test_context_length_rejection_compacts_and_retries_once(storage) -> None:
    def rejected():
        return ValidationError("maximum context length exceeded", error_code="llm_provider_http_400")

    service = _service(storage, None)
    thread_id = service.create_thread().thread.id
    model = Model(_reply("old " * 2_000), rejected(), _reply("ok"), rejected(), rejected())
    _turn(service, _say(service, thread_id, "1", "first"), model)
    _events, snapshot = _turn(service, _say(service, thread_id, "2", "second"), model)
    assert (len(model.summaries), len(model.requests)) == (1, 3)
    assert snapshot.messages[-1].text == "ok"

    with pytest.raises(ValidationError, match="maximum context"):
        _turn(service, _say(service, thread_id, "3", "third " * 500), model)
    assert (len(model.summaries), len(model.requests)) == (2, 5)


def test_editing_the_anchoring_message_drops_the_summary(storage) -> None:
    service = _service(storage)
    thread_id = service.create_thread().thread.id
    model = Model(_reply("old " * 2_000, 3_600), _reply("second"))
    _turn(service, _say(service, thread_id, "1", "first"), model)
    _events, snapshot = _turn(service, _say(service, thread_id, "2", "question"), model)
    anchor = snapshot.messages[2]
    edited = service.append_user_message(
        AppendUserMessageInput(
            thread_id=thread_id, client_submission_id="3", content_blocks=[{"type": "text", "text": "edited"}],
            replacement=UserMessageReplacement(message_id=anchor.id, confirmed_following_ids=(snapshot.messages[3].id,)),
        ),
        expected_frontier_id=snapshot.messages[-1].id,
    )
    assert not edited.compactions
    service.delete_thread(thread_id)


@pytest.mark.parametrize("occupancy", [None, 2_990])
def test_no_compaction_below_the_trigger_or_without_reported_usage(storage, occupancy) -> None:
    service = _service(storage)
    thread_id = service.create_thread().thread.id
    model = Model(_reply("old " * 4_000, occupancy), _reply("second"))
    _turn(service, _say(service, thread_id, "1", "first"), model)
    _turn(service, _say(service, thread_id, "2", "second"), model)
    assert not model.summaries


def _chunks(requests: list, payload) -> list[dict]:
    requests.append(payload)
    text = "old " * 2_000 if len(requests) == 1 else "answer"
    return [
        {"choices": [{"index": 0, "delta": {"content": text}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 3_500, "completion_tokens": 100}},
    ]


def _two_turns(storage, llm_service) -> None:
    service = LLMConversationService(session_factory=storage.session_factory, llm_service=llm_service)
    thread_id = service.create_thread().thread.id
    for key in ("1", "2"):
        _turn(service, _say(service, thread_id, key, "question"), None)
    assert service.get_thread_snapshot(thread_id).compactions[0].summary == "answer"


def test_hosted_gateway_uses_the_reported_window_and_its_own_output_limit(storage, monkeypatch) -> None:
    requests: list = []

    def post_stream(_self, payload):
        _chat_request(payload)  # The gateway rejects shapes outside its contract.
        return _chunks(requests, payload)

    monkeypatch.setattr(_ConsumerChat, "_post_stream", post_stream)
    account = SimpleNamespace(chat=True, chatContextWindow=WINDOW, chatModels=None)
    session = SimpleNamespace(
        api_url="http://gateway.invalid", gateway_url="http://gateway.invalid", active=SimpleNamespace(token="t", account=account)
    )
    _two_turns(storage, ConsumerLLMService(session))
    assert not any("max_completion_tokens" in request for request in requests)
    assert {request["model"] for request in requests} == {"chat"}
    assert "tools" not in requests[1]


def test_self_deployed_summary_uses_the_model_output_limit(storage, monkeypatch) -> None:
    requests: list = []
    monkeypatch.setattr(
        OpenAICompatibleChatProvider, "_post_stream", lambda _self, payload: _chunks(requests, payload)
    )
    _two_turns(storage, _llm())
    assert len(requests) == 3
    assert not any("max_completion_tokens" in request for request in requests)


def test_trigger_leaves_a_fixed_reserve_that_shrinks_for_small_windows() -> None:
    assert [should_compact(size, 128_000) for size in (111_616, 111_617)] == [False, True]
    assert [should_compact(size, 32_000) for size in (24_000, 24_001)] == [False, True]


def test_messages_added_since_the_last_report_count_towards_the_trigger(storage) -> None:
    service = _service(storage)
    thread_id = service.create_thread().thread.id
    model = Model(_reply("old " * 2_000, 2_000), _reply("second"))
    _turn(service, _say(service, thread_id, "1", "first"), model)
    _turn(service, _say(service, thread_id, "2", "pasted " * 400), model)
    assert len(model.summaries) == 1


def test_a_truncated_summary_is_discarded_and_the_full_history_is_sent(storage) -> None:
    service = _service(storage)
    thread_id = service.create_thread().thread.id
    model = Model(_reply("old " * 2_000, 3_500), _reply("second"))
    model.truncated = True
    _turn(service, _say(service, thread_id, "1", "first question"), model)
    _events, snapshot = _turn(service, _say(service, thread_id, "2", "second question"), model)
    assert len(model.summaries) == 1
    assert not snapshot.compactions
    assert any(block.text == "first question" for row in model.requests[-1] for block in row.content_blocks)


def test_the_next_summary_updates_the_previous_one(storage) -> None:
    service = _service(storage)
    thread_id = service.create_thread().thread.id
    model = Model(_reply("old " * 2_000, 3_500), _reply("new " * 2_000, 3_500), _reply("third"))
    for key in ("1", "2", "3"):
        _turn(service, _say(service, thread_id, key, f"question {key}"), model)
    first, second = (request[1].content for request in model.summaries)
    assert "<previous-summary>" not in first
    assert "<previous-summary>\nSUMMARY-1\n</previous-summary>" in second


def test_the_output_limit_is_recognized_in_both_response_forms() -> None:
    whole = {"choices": [{"message": {"content": "cut"}, "finish_reason": "length"}]}
    chunks = [
        {"choices": [{"index": 0, "delta": {"content": "cut"}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "length"}]},
    ]
    assert openai_codec.parse_chat_completion(whole).truncated
    assert list(openai_codec.parse_chat_stream(iter(chunks)))[-1].response.truncated


@pytest.mark.parametrize("names", [("prompt_tokens", "completion_tokens"), ("input_tokens", "output_tokens")])
def test_usage_is_read_from_both_wire_shapes(names) -> None:
    response = openai_codec.parse_chat_completion(
        {"choices": [{"message": {"content": "ok"}}], "usage": dict(zip(names, (70, 30), strict=True))}
    )
    assert (response.usage_payload["input_tokens"], response.usage_payload["output_tokens"]) == (70, 30)


def test_context_length_errors_are_recognised_without_matching_other_limits() -> None:
    assert is_context_length_error(ValidationError("too large", error_code="request_too_large"))
    assert not is_context_length_error(
        ValidationError("max_tokens is invalid", error_code="llm_provider_http_400")
    )
