"""User-message transactions within LLMConversationService. No provider calls or file imports here."""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from typing import Protocol

from sqlmodel import Session

from ...exceptions import ValidationError
from ..storage.models import ConversationMessageKind, ConversationMessageRow
from .conversation_messages import validate_user_append_messages
from .conversation_models import AppendUserMessageInput, ConversationSnapshot, SubmissionClaim, _utc_now
from .conversation_runtime import ConversationRuntime
from .conversation_titles import ThreadTitles
from .messages import SourceAttachmentBlock, blocks_to_json


class PreparedAttachments(Protocol):
    """Attachment owner registers files only for an accepted, non-duplicate message."""

    def register_in(self, session: Session) -> AbstractContextManager[None]:
        """Stage registrations in the writer's transaction. Retain files only after its commit returns."""
        ...


class UserSubmissions:
    """A claim spans preparation and sampling. Appending rechecks the durable frontier inside the transaction."""

    def __init__(self, runtime: ConversationRuntime, titles: ThreadTitles) -> None:
        self._runtime = runtime
        self._titles = titles

    def claim(
        self,
        *,
        thread_id: int | None,
        client_submission_id: str,
        expected_frontier_id: int | None = None,
    ) -> SubmissionClaim:
        normalized_id = _submission_id(client_submission_id)
        if thread_id is None:
            return SubmissionClaim(thread_id=None, expected_frontier_id=None, client_submission_id=normalized_id)
        runtime = self._runtime
        with runtime.pending_lock, runtime.gate(thread_id):
            snapshot = runtime.snapshot(thread_id)
            if expected_frontier_id is None and snapshot.messages:
                expected_frontier_id = snapshot.messages[-1].id
            existing_id = _accepted_message_id(snapshot.messages, normalized_id)
            if existing_id is not None:
                return SubmissionClaim(
                    thread_id=thread_id, expected_frontier_id=expected_frontier_id,
                    client_submission_id=normalized_id, existing_message_id=existing_id,
                )
            validate_user_append_messages(snapshot.messages, expected_frontier_id)
            control = runtime.control_locked(thread_id)
            if control.submission is not None:
                raise ValidationError("A submission is already active for this Thread.")
            control.submission = SubmissionClaim(
                thread_id=thread_id,
                expected_frontier_id=expected_frontier_id,
                client_submission_id=normalized_id,
                initial_title_eligible=self._titles.is_initial_title_eligible(snapshot),
            )
            return control.submission

    def append(
        self,
        input_data: AppendUserMessageInput,
        *,
        expected_frontier_id: int | None = None,
        attachments: PreparedAttachments | None = None,
    ) -> ConversationSnapshot:
        """新消息与附件登记一起提交并解除暂停。重复提交只读快照，不登记附件。

        替换时在同一事务核对、截断和追加。确认失效时原历史和已登记的数据不变。
        """
        client_submission_id = _submission_id(input_data.client_submission_id)
        runtime = self._runtime
        with runtime.pending_lock, runtime.gate(input_data.thread_id), runtime.sessions() as session:
            control = runtime.control_locked(input_data.thread_id)
            current = runtime.read_snapshot(session, input_data.thread_id)
            thread, messages = current.thread, current.messages
            if _accepted_message_id(messages, client_submission_id) is not None:
                return current
            validate_user_append_messages(messages, expected_frontier_id)
            canonical_blocks = tuple(input_data.content_blocks)
            if any(isinstance(block, SourceAttachmentBlock) for block in canonical_blocks):
                raise ValidationError(
                    "SourceAttachmentBlock is a legacy presentation block and cannot be written to a new User Message."
                )
            sequence_index = len(messages)
            if replacement := input_data.replacement:
                edit = replacement.prepare(messages, canonical_blocks)
                runtime.repository.delete_message_suffix(session, edit.removed)
                sequence_index = edit.sequence_index
                canonical_blocks = edit.content_blocks
            row = ConversationMessageRow(
                thread_id=input_data.thread_id,
                sequence_index=sequence_index,
                kind=ConversationMessageKind.USER,
                client_submission_id=client_submission_id,
                content_payload={"blocks": blocks_to_json(canonical_blocks)},
                created_at=_utc_now(),
            )
            runtime.repository.append_message(session, row)
            thread.updated_at = _utc_now()
            session.add(thread)
            with attachments.register_in(session) if attachments is not None else nullcontext():
                session.commit()
            # Only a committed new user message resumes the thread.
            control.paused = False
            return ConversationSnapshot(
                thread=thread,
                messages=runtime.repository.list_messages(session, input_data.thread_id),
            )

def _submission_id(value: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValidationError("Client submission ID cannot be empty.")
    return normalized


def _accepted_message_id(messages: list[ConversationMessageRow], submission_id: str) -> int | None:
    return next((row.id for row in messages if row.client_submission_id == submission_id), None)
