"""Attachment admission, transaction rollback, and retained datasets after an edit."""

from contextlib import closing

import pytest

from xenix.exceptions import ValidationError
from xenix.services.agent import AgentHarnessService, SubmitUserTurnInput
from xenix.services.agent.source_attachments import SourceAttachmentInput
from xenix.services.dataset_contracts import DatasetAttachmentInput
from xenix.services.dataset_service import DatasetService
from xenix.services.llm import (
    AgentToolRegistry,
    LLMConversationService,
    ProviderResponse,
)
from xenix.services.llm.conversation_models import UserMessageReplacement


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
