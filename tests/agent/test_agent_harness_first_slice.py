import io
import json
from contextlib import closing
from threading import Event
from urllib.error import HTTPError

import pytest
from pydantic import BaseModel, ConfigDict

from xenix.exceptions import NotFoundError, ValidationError
from xenix.services.agent import AgentHarnessService, SubmitUserTurnInput
from xenix.services.agent.source_attachments import SourceAttachmentInput
from xenix.services.dataset_contracts import DatasetAttachmentInput
from xenix.services.dataset_service import DatasetService
from xenix.services.llm import (
    AgentToolRegistry,
    AppendUserMessageInput,
    FrozenLLMSettingsSource,
    LLMConversationService,
    LLMProviderConfig,
    LLMService,
    LLMSettings,
    ProviderResponse,
    ProviderToolCall,
    ToolSuccess,
)
from xenix.services.llm.providers import ProviderStreamEvent
from xenix.services.llm.tool_protocol import AgentTool
from xenix.services.llm.conversation_models import UserMessageReplacement


class EmptyToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


def test_source_batch_rolls_back_on_close_or_late_failure_and_retries_once(storage, app_paths, tmp_path, monkeypatch):
    class Provider:
        def complete(self, messages, _tools):
            return ProviderResponse(assistant_content_blocks=[{"type": "text", "text": "Ready."}])

    datasets = DatasetService(storage.session_factory, app_paths)
    harness = AgentHarnessService(
        conversation_service=LLMConversationService(
            session_factory=storage.session_factory, tool_registry=AgentToolRegistry(),
        ),
        provider=Provider(),
        dataset_service=datasets,
    )
    thread_id = harness.create_thread().thread.id
    first, second = tmp_path / "first.csv", tmp_path / "second.csv"
    first.write_text("x,y\n1,2\n", encoding="utf-8")
    request = SubmitUserTurnInput(
        thread_id=thread_id, text="Review both", client_submission_id="two-files",
        source_attachments=[SourceAttachmentInput(file_path=str(path)) for path in (first, second)],
    )
    copies = app_paths.state / "datasets" / "imported"
    with closing(harness.submit_user_turn_stream(request)) as stream:
        assert next(stream).attachment_import.source_index == 0
        assert next(stream).attachment_import.source_index == 1
        assert len(list(copies.glob("*.parquet"))) == 1
        assert not datasets.list_datasets()
    assert not list(copies.glob("*.parquet"))
    with pytest.raises(ValidationError, match="no longer available"):
        list(harness.submit_user_turn_stream(request))
    assert not datasets.list_datasets()
    assert not list(copies.glob("*.parquet"))
    assert not harness.get_thread_snapshot(thread_id).messages

    second.write_text("x,y\n3,4\n", encoding="utf-8")
    with monkeypatch.context() as patch:
        create = datasets._datasets.create

        def fail_after_write(session, row):
            create(session, row)
            raise OSError("registration failed")

        patch.setattr(datasets._datasets, "create", fail_after_write)
        with pytest.raises(OSError, match="registration failed"):
            list(harness.submit_user_turn_stream(request))
    assert not datasets.list_datasets()
    assert not list(copies.glob("*.parquet"))
    assert not harness.get_thread_snapshot(thread_id).messages
    list(harness.submit_user_turn_stream(request))
    ids = {row.id for row in datasets.list_datasets()}
    assert len(ids) == 2
    harness.pause_thread(thread_id)
    assert len(list(harness.submit_user_turn_stream(request))) == 1
    assert harness.is_thread_paused(thread_id)
    assert {row.id for row in datasets.list_datasets()} == ids
    list(harness.submit_user_turn_stream(SubmitUserTurnInput(thread_id=thread_id, text="Continue")))
    assert not harness.is_thread_paused(thread_id)
    before = [message.id for message in harness.get_thread_snapshot(thread_id).messages]
    stale = SubmitUserTurnInput(
        thread_id=thread_id, text="Changed", source_attachments=request.source_attachments,
        replacement=UserMessageReplacement(message_id=before[0]),
    )
    with pytest.raises(ValidationError, match="following this edit have changed"):
        list(harness.submit_user_turn_stream(stale))
    assert {row.id for row in datasets.list_datasets()} == ids
    assert len(list(copies.glob("*.parquet"))) == 2
    assert [message.id for message in harness.get_thread_snapshot(thread_id).messages] == before


@pytest.mark.parametrize("arrives_during_tool", [False, True])
def test_steering_yields_at_complete_exchange_boundary(storage, arrives_during_tool: bool) -> None:
    steer = Event()
    executed = []
    registry = AgentToolRegistry()

    def run_tool(_input, _context):
        executed.append("ran")
        if arrives_during_tool:
            steer.set()
        return ToolSuccess(value={"ok": True})

    registry.register(AgentTool(
        name="test.record", provider_name="test_record", description="Record",
        input_model=EmptyToolInput, implementation=run_tool,
    ))

    class Provider:
        calls = 0

        def complete(self, messages, _tools):
            self.calls += 1
            if self.calls == 1:
                if not arrives_during_tool:
                    steer.set()
                return ProviderResponse(tool_calls=[
                    ProviderToolCall(
                        provider_call_id=f"call-{index}", tool_name="test.record",
                        provider_name="test_record", arguments={},
                    )
                    for index in range(2)
                ])
            assert [message.content_blocks[0].text for message in messages if message.role == "user"] == [
                "Original work", "Steer here",
            ]
            return ProviderResponse(assistant_content_blocks=[{"type": "text", "text": "Redirected."}])

    provider = Provider()
    harness = AgentHarnessService(
        conversation_service=LLMConversationService(
            session_factory=storage.session_factory, tool_registry=registry,
        ),
        provider=provider,
    )
    events = list(harness.submit_user_turn_stream(
        SubmitUserTurnInput(text="Original work"), should_steer=steer.is_set,
    ))
    assert events[-1].is_final and provider.calls == 1
    snapshot = events[-1].snapshot
    assert snapshot is not None
    assert snapshot.messages[0].kind.value == "user"
    calls = {message.id for message in snapshot.messages if message.kind.value == "tool_call"}
    results = {message.tool_call_message_id for message in snapshot.messages if message.kind.value == "tool_result"}
    assert calls == results
    assert len(snapshot.messages) == (5 if arrives_during_tool else 1)
    assert len(executed) == (2 if arrives_during_tool else 0)
    redirected = harness.submit_user_turn(SubmitUserTurnInput(thread_id=snapshot.thread.id, text="Steer here"))
    assert redirected.messages[-1].text == "Redirected."


@pytest.mark.parametrize(("retained", "expected"), [(None, [1, 2, 3]), ((), []), ((3, 1), [1, 3])])
def test_edit_retains_selected_datasets_in_original_order(storage, retained, expected):
    class Provider:
        def complete(self, messages, _tools):
            return ProviderResponse(assistant_content_blocks=[{"type": "text", "text": "Done."}])

    harness = AgentHarnessService(
        conversation_service=LLMConversationService(
            session_factory=storage.session_factory, tool_registry=AgentToolRegistry(),
        ),
        provider=Provider(),
    )
    original = harness.submit_user_turn(SubmitUserTurnInput(
        text="Original",
        dataset_attachments=[
            DatasetAttachmentInput(dataset_id=i, name=f"Sheet {i}", row_count=1, column_count=1) for i in (1, 2, 3)
        ],
    ))
    thread_id, target = original.thread.id, original.messages[0].id
    draft = harness.message_draft(thread_id, target)
    edited = harness.submit_user_turn(SubmitUserTurnInput(
        thread_id=thread_id, text="Updated",
        replacement=UserMessageReplacement(
            message_id=target, confirmed_following_ids=draft.following_ids, retained_dataset_ids=retained,
        ),
    ))
    current = harness.message_draft(thread_id, edited.messages[0].id)
    assert [dataset for item in current.attachments for dataset in item.dataset_ids] == expected


def test_edit_requires_current_suffix_confirmation_and_replays_from_replacement(storage) -> None:
    registry = AgentToolRegistry()
    registry.register(AgentTool(
        name="test.record", provider_name="test_record", description="Record",
        input_model=EmptyToolInput, implementation=lambda _input, _context: ToolSuccess(value={"ok": True}),
    ))

    class Provider:
        calls = 0

        def complete(self, messages, _tools):
            self.calls += 1
            if self.calls == 2:
                return ProviderResponse(tool_calls=[ProviderToolCall(
                    provider_call_id="previous-call", tool_name="test.record",
                    provider_name="test_record", arguments={},
                )])
            if self.calls == 4:
                assert [message.content_blocks[0].text for message in messages if message.role == "user"] == [
                    "Keep this", "Revised request",
                ]
                assert not any(message.role == "tool" for message in messages)
            return ProviderResponse(assistant_content_blocks=[{"type": "text", "text": "Done."}])

    harness = AgentHarnessService(
        conversation_service=LLMConversationService(
            session_factory=storage.session_factory, tool_registry=registry,
        ),
        provider=Provider(),
    )
    first = harness.submit_user_turn(SubmitUserTurnInput(text="Keep this"))
    previous = harness.submit_user_turn(SubmitUserTurnInput(thread_id=first.thread.id, text="Replace this"))
    before = [row.id for row in previous.messages]
    request = SubmitUserTurnInput(
        thread_id=first.thread.id,
        text="Revised request",
        replacement=UserMessageReplacement(message_id=before[2]),
    )
    with pytest.raises(ValidationError, match="following this edit have changed"):
        harness.submit_user_turn(request)
    assert [row.id for row in harness.get_thread_snapshot(first.thread.id).messages] == before
    draft = harness.message_draft(first.thread.id, before[2])
    assert draft.following_ids == tuple(before[3:])
    request.replacement = UserMessageReplacement(message_id=before[2], confirmed_following_ids=draft.following_ids)
    revised = harness.submit_user_turn(request)
    after = [row.id for row in revised.messages]
    assert after[:2] == before[:2]
    assert len(after) == 4
    assert set(after[2:]).isdisjoint(before)


@pytest.mark.parametrize("reopen", [False, True])
def test_harness_switches_models_and_continues_after_terminal_request_failure(
    monkeypatch, storage, reopen: bool,
) -> None:
    def response(request, *, timeout):
        assert timeout == 120
        payload = json.loads(request.data)
        if payload["model"] == "broken":
            raise HTTPError(request.full_url, 401, "Unauthorized", {}, io.BytesIO(b"{}"))
        assert request.full_url == "https://models.example.test/v1/chat/completions"
        assert payload["model"] == "working"
        messages = [message for message in payload["messages"] if message["role"] == "user"]
        assert [message["content"] for message in messages] == ["First question", "Second question"]
        return io.BytesIO(b'data: {"choices":[{"delta":{"content":"Recovered."}}]}\n\ndata: [DONE]\n\n')

    monkeypatch.setattr("xenix.services.llm.providers.request.urlopen", response)
    llm = LLMService(FrozenLLMSettingsSource(LLMSettings(
        providers=[LLMProviderConfig(
            key="models", base_url="https://models.example.test",
            api_key="example-key", models=["broken", "working"],
        )],
        retry_attempts=1,
    )))

    def new_harness() -> AgentHarnessService:
        return AgentHarnessService(
            conversation_service=LLMConversationService(
                session_factory=storage.session_factory, tool_registry=AgentToolRegistry(), llm_service=llm,
            ),
            llm_service=llm,
        )

    harness = new_harness()
    thread_id = harness.create_thread(fq_model_key="models/broken").thread.id
    first = SubmitUserTurnInput(thread_id=thread_id, text="First question")
    with closing(harness.submit_user_turn_stream(first)) as stream:
        assert next(stream).kind == "snapshot"
        with pytest.raises(ValidationError, match="submission is already active"):
            harness.submit_user_turn(
                SubmitUserTurnInput(thread_id=thread_id, fq_model_key="models/working", text="Too soon"),
            )
        with pytest.raises(ValidationError, match="401"):
            list(stream)
    assert [message.kind.value for message in harness.get_thread_snapshot(thread_id).messages] == ["user"]

    if reopen:
        harness = new_harness()
    recovered = harness.submit_user_turn(
        SubmitUserTurnInput(thread_id=thread_id, fq_model_key="models/working", text="Second question"),
    )
    assert [message.kind.value for message in recovered.messages] == ["user", "user", "assistant"]
    assert recovered.messages[-1].text == "Recovered."


def test_harness_returns_invalid_arguments_to_model_for_repair(storage) -> None:
    class InspectInput(BaseModel):
        model_config = ConfigDict(extra="forbid")
        row_limit: int

    executed = []
    registry = AgentToolRegistry()
    registry.register(AgentTool(
        name="data.inspect", provider_name="data_inspect", description="inspect",
        input_model=InspectInput,
        implementation=lambda arguments, _context: (
            executed.append(arguments.row_limit) or ToolSuccess(value={"rows": arguments.row_limit})
        ),
    ))

    class RepairingProvider:
        calls = 0

        def complete(self, messages, _tools):
            self.calls += 1
            if self.calls == 2:
                failure = messages[-1].tool_result_value
                assert failure["type"] == "tool_failure"
                assert failure["details"]["validation_errors"][0]["field"] == "row_limit"
            if self.calls <= 2:
                return ProviderResponse(tool_calls=[ProviderToolCall(
                    provider_call_id=f"inspect-{self.calls}", tool_name="data.inspect",
                    provider_name="data_inspect",
                    arguments={"row_limit": "invalid" if self.calls == 1 else 3},
                )])
            return ProviderResponse(assistant_content_blocks=[{"type": "text", "text": "Done."}])

    provider = RepairingProvider()
    harness = AgentHarnessService(
        conversation_service=LLMConversationService(
            session_factory=storage.session_factory, tool_registry=registry,
        ),
        provider=provider,
    )
    snapshot = harness.submit_user_turn(SubmitUserTurnInput(text="Inspect three rows"))
    assert executed == [3]
    assert provider.calls == 3
    assert [message.kind.value for message in snapshot.messages] == [
        "user", "tool_call", "tool_result", "tool_call", "tool_result", "assistant",
    ]
    assert snapshot.messages[2].value_payload["type"] == "tool_failure"
    assert snapshot.messages[4].value_payload == {"rows": 3}


def test_paged_skill_reading_and_tool_activation_survive_history_reload(storage, tmp_path):
    from dataclasses import replace
    from xenix.services.agent.composition import (
        agent_skill_activated_skill_names, agent_context_messages, register_agent_skill_tools,
    )
    from xenix.services.agent.skill_catalog import AgentSkillCatalog
    from xenix.services.agent.tool_catalog import AgentToolCatalog

    registry = AgentToolRegistry(paged_results_dir=tmp_path / "pages")
    catalog = AgentSkillCatalog([
        replace(skill, body=skill.body + "\nExtended instructions. " * 4000)
        for skill in AgentSkillCatalog.from_default_catalog().list_skills()
    ])
    executed = []
    for name in ("data.query", "data.transform"):
        registry.register(AgentTool(
            name=name,
            provider_name=name.replace(".", "_"),
            description=name,
            input_model=EmptyToolInput,
            implementation=lambda _args, context: executed.append(context.tool_call_message_id) or ToolSuccess({"ok": True}),
        ))
    conversation = LLMConversationService(
        session_factory=storage.session_factory, tool_registry=registry,
        context_messages_provider=lambda snapshot: agent_context_messages(catalog, tools_catalog, snapshot),
    )
    register_agent_skill_tools(registry, catalog)
    tools_catalog = AgentToolCatalog(registry.list_specs())
    registry.register(tools_catalog.activation_tool())

    class Provider:
        calls = 0
        page_id = None

        def complete(self, messages, tools):
            self.calls += 1
            names = {tool.name for tool in tools}
            assert "result.page" in names
            if self.calls == 1:
                assert "data.query" not in names
                name, arguments = "agent.skill.activate", {"name": "xenix-data-analysis"}
            elif self.calls == 2:
                assert not {"data.query", "data.transform"} & names
                page = messages[-1].tool_result_value
                self.page_id = page["result_id"]
                name, arguments = "result.page", {"result_id": self.page_id, "offset": 1024, "limit": 4096}
            elif self.calls == 3:
                assert messages[-1].tool_result_value["result_id"] == self.page_id
                assert messages[-1].tool_result_value["offset"] == 1024
                assert not {"data.query", "data.transform"} & names
                name, arguments = "agent.tools.activate", {"names": ["data", "data.query"]}
            elif self.calls == 4:
                assert {"data.query", "data.transform"} <= names
                name, arguments = "data.query", {}
            else:
                return ProviderResponse(assistant_content_blocks=[{"type": "text", "text": "Done."}])
            return ProviderResponse(tool_calls=[ProviderToolCall(
                provider_call_id=f"call-{self.calls}", tool_name=name,
                provider_name=name.replace(".", "_"), arguments=arguments,
            )])

    harness = AgentHarnessService(
        conversation_service=conversation, provider=Provider(),
        tool_name_scope_provider=tools_catalog.scope_names,
    )
    snapshot = harness.submit_user_turn(SubmitUserTurnInput(text="分析数据"))
    reloaded = conversation.get_thread_snapshot(snapshot.thread.id)
    assert agent_skill_activated_skill_names(reloaded) == {"xenix-data-analysis"}
    assert "data.transform" in tools_catalog.scope_names(reloaded)
    assert executed == [snapshot.messages[-3].id]


class InspectDatasetInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset_id: int


class ToolThenTextProvider:
    def __init__(self) -> None:
        self.calls = 0

    def complete(self, _messages, _tools):
        self.calls += 1
        if self.calls == 1:
            return ProviderResponse(
                tool_calls=[ProviderToolCall(
                    provider_call_id="provider-call-1", tool_name="data.inspect",
                    provider_name="data_inspect", arguments={"dataset_id": 101},
                )]
            )
        return ProviderResponse(assistant_content_blocks=[{"type": "text", "text": "Dataset inspected."}])


def test_harness_coordinates_tool_but_llm_service_commits_messages(storage) -> None:
    registry = AgentToolRegistry()
    registry.register(AgentTool(
        name="data.inspect",
        provider_name="data_inspect",
        description="inspect",
        input_model=InspectDatasetInput,
        implementation=lambda arguments, _context: ToolSuccess({"dataset_id": arguments.dataset_id, "ok": True}),
    ))
    provider = ToolThenTextProvider()
    harness = AgentHarnessService(
        conversation_service=LLMConversationService(
            session_factory=storage.session_factory, tool_registry=registry,
        ),
        provider=provider,
    )

    snapshot = harness.submit_user_turn(SubmitUserTurnInput(text="Inspect it"))

    assert [message.kind.value for message in snapshot.messages] == [
        "user", "tool_call", "tool_result", "assistant",
    ]
    call, result = snapshot.messages[1:3]
    assert result.tool_call_message_id == call.id
    assert result.value_payload == {"dataset_id": 101, "ok": True}
    assert provider.calls == 2

    harness.delete_thread(snapshot.thread.id)
    with pytest.raises(NotFoundError):
        harness.get_thread_snapshot(snapshot.thread.id)


def test_direct_xtt_tool_result_has_one_value_across_storage_provider_and_chatbot(storage) -> None:
    """The Tool itself chooses XTT; neither consumer derives another result."""

    canonical_xtt = (
        "shape: 1 rows × 1 columns\n"
        "returned_rows: 1\n"
        "\n"
        "schema:\n"
        "  total: int\n"
        "\n"
        "data:\n"
        "| # | total |\n"
        "|---:|---:|\n"
        "| 1 | 42 |"
    )
    registry = AgentToolRegistry()
    registry.register(AgentTool(
        name="data.query",
        provider_name="data_query",
        description="query",
        input_model=EmptyToolInput,
        implementation=lambda _arguments, _context: ToolSuccess(value=canonical_xtt),
    ))
    class _CapturingProvider:
        def __init__(self) -> None:
            self.calls = 0
            self.requests = []

        def complete(self, messages, _tools):
            self.requests.append(list(messages))
            self.calls += 1
            if self.calls == 1:
                return ProviderResponse(
                    tool_calls=[
                        ProviderToolCall(
                            provider_call_id="query-1",
                            tool_name="data.query",
                            provider_name="data_query",
                            arguments={},
                        )
                    ]
                )
            return ProviderResponse(assistant_content_blocks=[{"type": "text", "text": "Done."}])

    provider = _CapturingProvider()
    harness = AgentHarnessService(
        conversation_service=LLMConversationService(
            session_factory=storage.session_factory,
            tool_registry=registry,
        ),
        provider=provider,
    )

    snapshot = harness.submit_user_turn(SubmitUserTurnInput(text="Query it"))

    result = next(message for message in snapshot.messages if message.kind.value == "tool_result")
    assert result.value_payload == canonical_xtt
    reloaded = harness.get_thread_snapshot(snapshot.thread.id)
    reloaded_result = next(message for message in reloaded.messages if message.kind.value == "tool_result")
    assert reloaded_result.value_payload == canonical_xtt
    provider_tool_message = next(message for message in provider.requests[1] if message.role == "tool")
    assert provider_tool_message.tool_result_value == canonical_xtt
    event = next(event for event in harness.project_chatbot_events(snapshot) if event.tool_name == "data.query")
    assert event.tool_result_value == canonical_xtt
    assert canonical_xtt in event.detail_blocks[0]["text"]


@pytest.mark.parametrize("streaming", [True, False])
def test_provider_handoff_owns_entire_tool_batch_even_when_paused(storage, streaming):
    executed = []
    registry = AgentToolRegistry()

    def pause_in_tool(_input, context):
        executed.append(context.tool_call_message_id)
        if len(executed) == 1:
            service.pause_thread(context.thread_id)
        return ToolSuccess(value="done")

    registry.register(AgentTool(
        name="test.pause", provider_name="test_pause", description="Pause",
        input_model=EmptyToolInput, implementation=pause_in_tool,
    ))

    class Provider:
        def complete(self, messages, tools):
            return ProviderResponse(tool_calls=[
                ProviderToolCall(provider_call_id=str(i), tool_name="test.pause", provider_name="test_pause", arguments={})
                for i in range(2)
            ])

        def stream(self, *, before_provider_request, messages, tools, **kwargs):
            before_provider_request()
            yield ProviderStreamEvent(tool_call_delta=True)
            yield ProviderStreamEvent(response=self.complete(messages, tools))

    provider = Provider()
    service = LLMConversationService(
        session_factory=storage.session_factory, tool_registry=registry, llm_service=provider if streaming else None,
    )
    thread = service.create_thread().thread
    original = service.append_user_message(AppendUserMessageInput(
        thread_id=thread.id, client_submission_id="first", content_blocks=[{"type": "text", "text": "Go"}],
    ))

    def sample():
        return service.sample_existing_frontier_stream(
            thread_id=thread.id, expected_frontier_id=original.messages[-1].id, provider=None if streaming else provider,
        )

    with closing(sample()) as abandoned:
        assert next(abandoned).kind == "sampling_started"
        if streaming:
            assert next(abandoned).kind == "tool_progress"
    assert service.get_thread_snapshot(thread.id).messages == original.messages
    pending = list(sample())[-1]
    assert pending.tool_count == 2 and not executed
    result = service.settle_sampling(pending.pending_message_id)
    assert service.is_thread_paused(thread.id)
    assert len(executed) == 2
    assert [row.tool_call_message_id for row in result.messages if row.kind.value == "tool_result"] == executed
    assert service.settle_sampling(pending.pending_message_id) is None


def test_paused_thread_admits_new_user_message_after_stop(storage) -> None:
    """Stopping during a provider retry must not block the next User Message.

    A user-facing Stop abandons the provisional sampling placeholder, leaving a
    USER frontier.  The next submission re-enters from that frontier instead of
    failing with "the existing Client frontier must be sampled first".
    """

    service = LLMConversationService(
        session_factory=storage.session_factory,
        tool_registry=AgentToolRegistry(),
    )

    thread = service.create_thread().thread
    first = service.append_user_message(
        AppendUserMessageInput(
            thread_id=thread.id,
            client_submission_id="sub-1",
            content_blocks=[{"type": "text", "text": "First"}],
        )
    )
    first_id = first.messages[-1].id
    pending = service.begin_sampling(thread_id=thread.id, expected_frontier_id=first_id)

    # Simulate Stop: pause the Thread, then discard the provisional placeholder
    # the way the next provider admit would after a retry loop is interrupted.
    service.pause_thread(thread.id)
    service.cancel_sampling(pending.pending_message_id)

    claim = service.claim_user_submission(
        thread_id=thread.id,
        expected_frontier_id=first_id,
        client_submission_id="sub-2",
    )
    assert claim.existing_message_id is None
    second = service.append_user_message(
        AppendUserMessageInput(
            thread_id=thread.id,
            client_submission_id="sub-2",
            content_blocks=[{"type": "text", "text": "Second"}],
        ),
        expected_frontier_id=claim.expected_frontier_id,
    )
    assert [message.kind.value for message in second.messages] == ["user", "user"]
