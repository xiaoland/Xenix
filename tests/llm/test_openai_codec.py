from __future__ import annotations

import pytest

from xenix.exceptions import ValidationError
from xenix.services.llm.openai_codec import parse_chat_completion, parse_chat_stream


def test_stream_and_complete_preserve_the_same_ordered_output_and_usage():
    usage = {"prompt_tokens": 2, "completion_tokens": 3}
    first = {"index": 0, "id": "a", "function": {"name": "inspect", "arguments": '{"id":1}'}}
    second = {"index": 1, "id": "b", "function": {"name": "list", "arguments": "{}"}}
    message = {"reasoning_content": "thought", "content": "ready", "tool_calls": [first, second]}
    complete = parse_chat_completion({"choices": [{"message": message}], "usage": usage})
    deltas = [
        {"reasoning_content": "thought", "content": "re"},
        {"tool_calls": [second, {"index": 0, "id": "a", "function": {"name": "inspect", "arguments": '{"id":'}}]},
        {"content": "ady", "tool_calls": [{"index": 0, "function": {"arguments": "1}"}}]},
    ]
    chunks = [{"choices": [{"delta": delta}]} for delta in deltas] + [{"choices": [], "usage": usage}]
    events = list(parse_chat_stream(iter(chunks)))
    assert [e.delta_text for e in events if e.delta_text] == ["re", "ady"]
    assert sum(e.is_tool_call_delta for e in events) == 2
    assert all(e.response is None for e in events[:-1])
    final = events[-1].response
    assert final.raw_payload == {"chunks": chunks}
    assert final.output_items == complete.output_items
    assert final.tool_calls == complete.tool_calls
    assert final.usage_payload == complete.usage_payload
    assert final.usage_payload["total_tokens"] == 5


@pytest.mark.parametrize("stream", [True, False])
def test_two_calls_cannot_claim_the_same_provider_id(stream):
    calls = [{"index": i, "id": "same", "function": {"name": "inspect", "arguments": "{}"}} for i in range(2)]
    with pytest.raises(ValidationError, match="duplicated"):
        if stream:
            list(parse_chat_stream(iter([{"choices": [{"delta": {"tool_calls": calls}}]}])))
        else:
            parse_chat_completion({"choices": [{"message": {"tool_calls": calls}}]})


@pytest.mark.parametrize("change", [{"id": "b"}, {"function": {"name": "other"}}])
def test_fragments_may_extend_arguments_but_not_change_tool_identity(change):
    first = {"index": 0, "id": "a", "function": {"name": "inspect"}}
    chunks = [
        {"choices": [{"delta": {"tool_calls": [call]}}]}
        for call in (first, {"index": 0, **change})
    ]
    with pytest.raises(ValidationError, match="changed"):
        list(parse_chat_stream(iter(chunks)))
