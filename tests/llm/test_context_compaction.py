from types import SimpleNamespace

import pytest
from pydantic import BaseModel, ConfigDict

from xenix.consumer_gateway import ConsumerLLMService, _chat_request, _ConsumerChat
from xenix.exceptions import ValidationError
from xenix.services.agent.chat_projection import ChatProjection
from xenix.services.llm import (
    AgentToolRegistry,
    AppendUserMessageInput,
    LLMConversationService,
    ProviderResponse,
    ProviderToolCall,
    ToolSuccess,
)
from xenix.services.llm.compaction import CompactionPolicy, is_context_length_error
from xenix.services.llm.conversation_models import UserMessageReplacement
from xenix.services.llm.tool_protocol import AgentTool

NOTE = "Earlier messages were summarized to keep this analysis going"
SMALL = CompactionPolicy(threshold_tokens=1_500, keep_recent_tokens=600)


class NoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _reply(text: str) -> ProviderResponse:
    return ProviderResponse(assistant_content_blocks=[{"type": "markdown", "text": text}])


class Model:
    """Answers summary requests (no tools, two messages) apart from turn requests."""

    def __init__(self, *turns) -> None:
        self.turns = list(turns)
        self.summaries: list = []
        self.requests: list = []

    def complete(self, messages, tools):
        if messages[0].content.startswith("You write a working summary"):
            self.summaries.append(messages)
            return _reply(f"SUMMARY-{len(self.summaries)}")
        self.requests.append(messages)
        turn = self.turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        return turn


def _service(storage, policy=SMALL):
    registry = AgentToolRegistry()
    registry.register(AgentTool(
        name="test.read", provider_name="test_read", description="Read", input_model=NoInput,
        implementation=lambda _input, _context: ToolSuccess(value="row " * 500),
    ))
    return LLMConversationService(
        session_factory=storage.session_factory, tool_registry=registry, compaction_policy=policy,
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


def test_threshold_compacts_once_and_reuses_the_stored_summary(storage) -> None:
    service = _service(storage)
    thread_id = service.create_thread().thread.id
    model = Model(_reply("old " * 2_000), _reply("second"), _reply("third"))
    _events, snapshot = _turn(service, _say(service, thread_id, "1", "first question"), model)
    assert not model.summaries

    events, snapshot = _turn(service, _say(service, thread_id, "2", "second question"), model)
    assert len(model.summaries) == 1
    assert "first question" in model.summaries[0][1].content
    assert [event.kind for event in events[:-1]] == ["sampling_started", "compacted"]
    sent = model.requests[-1]
    assert [row.role for row in sent] == ["system", "user", "user"]
    assert "SUMMARY-1" in sent[1].content
    # The timeline keeps every message and marks the point after the question that triggered it.
    assert len(snapshot.messages) == 4
    notes = ChatProjection(service, None).events(snapshot)
    assert [event.summary == NOTE for event in notes] == [False, False, False, True, False]

    _turn(service, _say(service, thread_id, "3", "third question"), model)
    assert len(model.summaries) == 1
    assert model.requests[-1][:2] == sent[:2]
    assert service.get_thread_snapshot(thread_id).compactions[0].summary == "SUMMARY-1"


def test_tool_loop_cut_keeps_calls_with_results_and_the_latest_question(storage) -> None:
    call = ProviderResponse(tool_calls=[
        ProviderToolCall(provider_call_id=key, tool_name="test.read", provider_name="test_read", arguments={})
        for key in ("a", "b")
    ])
    service = _service(storage, CompactionPolicy(threshold_tokens=1_000, keep_recent_tokens=600))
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

    service = _service(storage, CompactionPolicy())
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
    model = Model(_reply("old " * 2_000), _reply("second"))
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


def test_hosted_gateway_summarises_with_the_turn_model(storage, monkeypatch) -> None:
    requests: list = []

    def post_stream(_self, payload):
        _chat_request(payload)  # The gateway rejects shapes outside its contract.
        requests.append(payload)
        text = "old " * 2_000 if len(requests) == 1 else "answer"
        yield {"choices": [{"index": 0, "delta": {"content": text}, "finish_reason": "stop"}]}

    monkeypatch.setattr(_ConsumerChat, "_post_stream", post_stream)
    session = SimpleNamespace(
        api_url="http://gateway.invalid", active=SimpleNamespace(token="t", account=SimpleNamespace(chat=True)),
    )
    service = LLMConversationService(
        session_factory=storage.session_factory, llm_service=ConsumerLLMService(session), compaction_policy=SMALL,
    )
    thread_id = service.create_thread().thread.id
    for key in ("1", "2"):
        snapshot = _say(service, thread_id, key, "question")
        _turn(service, snapshot, None)
    assert len(requests) == 3
    assert {request["model"] for request in requests} == {"chat"}
    assert "tools" not in requests[1]
    assert service.get_thread_snapshot(thread_id).compactions[0].summary == "answer"


def test_context_length_errors_are_recognised_without_matching_other_limits() -> None:
    assert is_context_length_error(ValidationError("too large", error_code="request_too_large"))
    assert not is_context_length_error(
        ValidationError("max_tokens is invalid", error_code="llm_provider_http_400")
    )
