from xenix.services.agent.contracts import SubmitUserTurnInput
from xenix.services.llm.conversation_models import UserMessageReplacement
from xenix.ui.conversation.inputs import ConversationInputs, Submission
from xenix.ui.conversation.turn_controller import FailureRecovery


def test_switched_draft_failure_stays_with_original_submission():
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


def test_edit_then_steering_then_ordinary_input_and_pause():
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
