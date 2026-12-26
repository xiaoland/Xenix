from itertools import product

from xenix.services.agent.contracts import SubmitUserTurnInput
from xenix.services.llm.conversation_models import UserMessageReplacement
from xenix.ui.conversation.inputs import ConversationInputs, Submission, ThreadInput
from xenix.ui.conversation.turn_controller import FailureRecovery


def test_switched_draft_failure_stays_with_original_submission() -> None:
    inputs = ConversationInputs()
    original = inputs.select(None, 42)
    original.project_id = 7
    inputs.promote_draft(100)
    entry = Submission(SubmitUserTurnInput(text="first", client_submission_id="a"), holding_draft=True)
    assert inputs.begin(original, entry)
    original.leave_view("first", (), "model")
    current = inputs.select(None, 42)
    assert current is not original
    assert inputs.owner("a") is original
    assert original.fail("a", "offline", hosted=True) is FailureRecovery.PRESERVE_COMPOSER
    inputs.finish("a")
    assert original.paused and original.waiting == [entry]
    assert not original.draft_text and not current.waiting and not current.paused
    assert inputs.owner("a") is None


def test_edit_then_steering_then_ordinary_input_and_pause() -> None:
    lane = ConversationInputs().select(1, None)
    normal = Submission(SubmitUserTurnInput(text="normal"))
    urgent = Submission(SubmitUserTurnInput(text="steer"), steering=True)
    edit = Submission(SubmitUserTurnInput(text="edit", replacement=UserMessageReplacement(message_id=5)))
    for entry in (normal, urgent, edit):
        lane.enqueue(entry)
    assert lane.steer_requested.is_set()
    assert lane.take_next(selected=False) is None
    lane.set_paused(True)
    assert not lane.steer_requested.is_set() and lane.take_next(selected=True) is None
    lane.set_paused(False)
    assert lane.take_next(selected=True) is edit
    assert lane.take_next(selected=False) is urgent
    assert not lane.steer_requested.is_set()
    assert lane.take_next(selected=True) is normal


def test_dispatch_is_stable_and_preserves_failed_drafts() -> None:
    for trace in product(("normal", "steer", "edit", "failed-steer"), repeat=4):
        lane = ThreadInput()
        entries = []
        for index, kind in enumerate(trace):
            entry = Submission(
                SubmitUserTurnInput(
                    text=kind,
                    client_submission_id=str(index),
                    replacement=UserMessageReplacement(message_id=index + 1) if kind == "edit" else None,
                ),
                steering=kind in {"steer", "failed-steer"},
                failure="offline" if kind == "failed-steer" else "",
            )
            entries.append(entry)
            lane.enqueue(entry)

        lane.set_paused(True)
        assert not lane.steer_requested.is_set() and lane.take_next(selected=True) is None, trace
        lane.set_paused(False)
        expected = [item for kind in ("edit", "steer", "normal") for item in entries if item.input.text == kind]
        for i, item in enumerate(expected):
            assert not lane.can_submit_draft, trace
            assert lane.steer_requested.is_set() == any(other.steering for other in expected[i:]), trace
            if item.input.text == "edit":
                assert lane.take_next(selected=False) is None, trace
            assert lane.take_next(selected=item.input.text == "edit") is item, trace
        assert lane.can_submit_draft and lane.take_next(selected=True) is None, trace
        assert not lane.steer_requested.is_set(), trace
        assert lane.waiting == [item for item in entries if item.failure], trace
