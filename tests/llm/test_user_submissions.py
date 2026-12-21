import pytest

from xenix.exceptions import ValidationError
from xenix.services.llm.conversation import AppendUserMessageInput, LLMConversationService


def test_releasing_an_old_claim_does_not_release_an_identical_retry(storage):
    service = LLMConversationService(session_factory=storage.session_factory)
    thread_id = service.create_thread().thread.id
    first = service.claim_user_submission(thread_id=thread_id, client_submission_id="attempt")
    service.release_user_submission_claim(first)
    retry = service.claim_user_submission(thread_id=thread_id, client_submission_id="attempt")
    assert retry == first and retry is not first
    service.release_user_submission_claim(first)
    with pytest.raises(ValidationError, match="already active"):
        service.claim_user_submission(thread_id=thread_id, client_submission_id="next")
    with pytest.raises(ValidationError, match="submission is active"):
        service.delete_thread(thread_id)
    service.release_user_submission_claim(retry)
    service.delete_thread(thread_id)


def test_duplicate_submission_cannot_resume_or_replace_a_paused_thread(storage):
    service = LLMConversationService(session_factory=storage.session_factory)
    thread_id = service.create_thread().thread.id
    request = AppendUserMessageInput(
        thread_id=thread_id, client_submission_id="  same  ", content_blocks=[{"type": "text", "text": "First"}],
    )
    accepted = service.append_user_message(request).messages[0]
    service.pause_thread(thread_id)
    duplicate = service.claim_user_submission(thread_id=thread_id, client_submission_id="same")
    assert duplicate.existing_message_id == accepted.id
    repeated = service.append_user_message(request, expected_frontier_id=-1)
    assert [row.id for row in repeated.messages] == [accepted.id]
    assert service.is_thread_paused(thread_id)
    service.delete_thread(thread_id)
