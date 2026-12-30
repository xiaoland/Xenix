from __future__ import annotations

from itertools import product

from xenix.services.agent.chatbot_events import ChatbotEventStatus, build_thinking_chatbot_event
from xenix.services.agent.contracts import (
    AttachmentImportEvent,
    AttachmentImportProgress,
    AttachmentImportStatus,
    LiveChatEvent,
    SubmissionEvent,
    TurnSnapshot,
)
from xenix.services.llm.conversation_models import ConversationSnapshot
from xenix.services.storage.models import ConversationThreadRow
from xenix.ui.conversation.turn_controller import (
    ConversationTurnController,
    FailureRecovery,
    StopDisposition,
    TurnAction,
)


def _snapshot(thread_id: int) -> ConversationSnapshot:
    return ConversationSnapshot(thread=ConversationThreadRow(id=thread_id))


def _thinking() -> LiveChatEvent:
    return LiveChatEvent(
        kind="thinking",
        pending_message_id=102,
        thread_id=101,
        client_submission_id="generation-1",
        chatbot_event=build_thinking_chatbot_event(pending_message_id=102, status=ChatbotEventStatus.IN_PROGRESS),
    )


def test_matching_append_acknowledges_once_and_final_unlocks_turn() -> None:
    controller = ConversationTurnController()
    assert controller.begin("generation-1", attachment_count=2)
    append = TurnSnapshot(
        chatbot_events=[],
        client_submission_id="generation-1",
        pending_message_id=102,
        snapshot=_snapshot(101),
    )
    assert controller.route(append).acknowledge_composer is True
    assert controller.route(append).acknowledge_composer is False
    assert controller.busy is True
    final = TurnSnapshot(
        chatbot_events=[],
        client_submission_id="generation-1",
        snapshot=_snapshot(101),
        is_final=True,
    )
    assert controller.route(final).action is TurnAction.FINAL_SNAPSHOT
    assert controller.busy is False
    assert controller.active_submission_id is None


def test_attachment_index_is_bounded_by_pending_submission() -> None:
    controller = ConversationTurnController()
    assert controller.begin("generation-1", attachment_count=1)
    valid = AttachmentImportEvent(
        thread_id=101,
        client_submission_id="generation-1",
        attachment_import=AttachmentImportProgress(0, AttachmentImportStatus.PENDING),
    )
    invalid = AttachmentImportEvent(
        thread_id=101,
        client_submission_id="generation-1",
        attachment_import=AttachmentImportProgress(1, AttachmentImportStatus.FAILED),
    )
    assert controller.route(valid).attachment_index == 0
    assert controller.route(invalid).action is TurnAction.IGNORE
    controller.route(TurnSnapshot(chatbot_events=[], client_submission_id="generation-1", snapshot=_snapshot(101)))
    assert controller.route(valid).action is TurnAction.IGNORE
    assert not controller.begin("generation-2", attachment_count=0)


def test_old_generation_failure_and_event_cannot_disturb_new_turn() -> None:
    controller = ConversationTurnController()
    assert controller.begin("old", attachment_count=0)
    controller.select_thread(101)
    assert controller.begin("new", attachment_count=0)
    assert controller.fail("old") is FailureRecovery.IGNORE
    old_final = TurnSnapshot(chatbot_events=[], client_submission_id="old", snapshot=_snapshot(101), is_final=True)
    assert controller.route(old_final).action is TurnAction.IGNORE
    assert controller.active_submission_id == "new"


def test_pause_allows_only_matching_final_snapshot() -> None:
    controller = ConversationTurnController()
    controller.select_thread(101)
    assert controller.begin("generation-1", attachment_count=0)
    controller.mark_paused(101)
    final = TurnSnapshot(
        chatbot_events=[],
        client_submission_id="generation-1",
        snapshot=_snapshot(101),
        is_final=True,
    )
    assert controller.route(_thinking()).action is TurnAction.IGNORE
    assert controller.route(final).action is TurnAction.FINAL_SNAPSHOT


def test_failure_stop_and_shutdown_gates() -> None:
    controller = ConversationTurnController()
    assert controller.stop_disposition() is StopDisposition.NO_THREAD
    controller.select_thread(101)
    assert controller.begin("generation-1", attachment_count=0)
    assert controller.stop_disposition() is StopDisposition.PREPARING
    assert controller.fail("generation-1") is FailureRecovery.PRESERVE_COMPOSER
    assert controller.begin("generation-2", attachment_count=0)
    acknowledged = TurnSnapshot(
        chatbot_events=[],
        client_submission_id="generation-2",
        snapshot=_snapshot(101),
    )
    controller.route(acknowledged)
    assert controller.busy
    assert controller.stop_disposition() is StopDisposition.PAUSE
    assert controller.fail("generation-2") is FailureRecovery.RESTORE_SNAPSHOT
    controller.shutdown()
    assert controller.begin("generation-3", attachment_count=0) is False
    assert controller.fail("generation-3") is FailureRecovery.IGNORE


def test_first_terminal_event_wins_and_only_the_first_visible_append_acknowledges() -> None:
    key = "generation-1"
    events: dict[str, SubmissionEvent] = {
        "append": TurnSnapshot(chatbot_events=[], client_submission_id=key, snapshot=_snapshot(101)),
        "live": _thinking(),
        "final": TurnSnapshot(chatbot_events=[], client_submission_id=key, snapshot=_snapshot(101), is_final=True),
        "stale": TurnSnapshot(chatbot_events=[], client_submission_id="old", snapshot=_snapshot(99), is_final=True),
    }
    for trace in product((*events, "pause", "failure"), repeat=5):
        controller = ConversationTurnController()
        controller.select_thread(101)
        assert controller.begin(key, attachment_count=0)

        # The first terminal event ends ownership. Pause cuts off preview, but not the terminal event.
        terminal = next((i for i, step in enumerate(trace) if step in {"final", "failure"}), len(trace))
        preview = trace[:terminal]
        if "pause" in preview:
            preview = preview[:preview.index("pause")]
        ack = preview.index("append") if "append" in preview else None
        for i, step in enumerate(trace):
            if step == "pause":
                controller.mark_paused(101)
            elif step == "failure":
                recovery = FailureRecovery.IGNORE
                if i == terminal:
                    recovery = FailureRecovery.PRESERVE_COMPOSER if ack is None else FailureRecovery.RESTORE_SNAPSHOT
                assert controller.fail(key) is recovery, trace
            else:
                update = controller.route(events[step])
                if step == "final" and i == terminal:
                    assert update.action is TurnAction.FINAL_SNAPSHOT, trace
                elif i < len(preview) and step in {"append", "live"}:
                    assert update.action is (TurnAction.SNAPSHOT if step == "append" else TurnAction.LIVE_EVENT), trace
                else:
                    assert update.action is TurnAction.IGNORE, trace
                assert update.acknowledge_composer == (i == ack), trace
            assert controller.thread_id == 101, trace
            assert controller.active_submission_id == (key if i < terminal else None), trace
