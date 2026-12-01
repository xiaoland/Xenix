"""Classify Harness turn events without depending on Qt or service execution."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ...services.agent.harness_service import AgentHarnessStreamEvent


class TurnAction(Enum):
    IGNORE = "ignore"
    ATTACHMENT = "attachment"
    TITLE = "title"
    SNAPSHOT = "snapshot"
    FINAL_SNAPSHOT = "final_snapshot"
    LIVE_EVENT = "live_event"


class FailureRecovery(Enum):
    IGNORE = "ignore"
    PRESERVE_COMPOSER = "preserve_composer"
    RESTORE_SNAPSHOT = "restore_snapshot"


class StopDisposition(Enum):
    PREPARING = "preparing"
    NO_THREAD = "no_thread"
    PAUSE = "pause"


@dataclass(frozen=True)
class TurnUpdate:
    action: TurnAction
    acknowledge_composer: bool = False
    attachment_index: int | None = None
    activate_running: bool = False


@dataclass
class _ActiveSubmission:
    submission_id: str
    attachment_count: int
    acknowledged: bool = False


class ConversationTurnController:
    """Own the UI-local turn gate and classify one Harness event at a time."""

    def __init__(self) -> None:
        self._thread_id: int | None = None
        self._submission: _ActiveSubmission | None = None
        self._paused_thread_ids: set[int] = set()
        self._closed = False

    @property
    def thread_id(self) -> int | None:
        return self._thread_id

    @property
    def busy(self) -> bool:
        return self._submission is not None

    @property
    def active_submission_id(self) -> str | None:
        return self._submission.submission_id if self._submission is not None else None

    def begin(self, submission_id: str, attachment_count: int) -> bool:
        if attachment_count < 0:
            raise ValueError("attachment_count must not be negative")
        if self._closed or self.busy:
            return False
        self._submission = _ActiveSubmission(submission_id, attachment_count)
        if self._thread_id is not None:
            self._paused_thread_ids.discard(self._thread_id)
        return True

    def select_thread(self, thread_id: int | None) -> None:
        if self._closed:
            return
        self._thread_id = thread_id
        self._submission = None

    def route(self, event: AgentHarnessStreamEvent) -> TurnUpdate:
        if self._closed or not self._event_belongs_to_current_stream(event):
            return TurnUpdate(TurnAction.IGNORE)
        kind = event.kind
        event_thread_id = event.thread_id
        if self._thread_id is None and event_thread_id is not None:
            self._thread_id = event_thread_id
        is_final = event.is_final
        if event_thread_id in self._paused_thread_ids and not (kind == "snapshot" and is_final):
            return TurnUpdate(TurnAction.IGNORE)
        if kind == "attachment_import":
            return self._route_attachment(event)
        if kind == "title" and event.snapshot is not None:
            return TurnUpdate(TurnAction.TITLE)
        if kind == "snapshot" and event.snapshot is not None:
            return self._route_snapshot(event)
        if kind in {"chatbot_event", "thinking", "activity", "connection"} and event.chatbot_event is not None:
            return TurnUpdate(TurnAction.LIVE_EVENT, activate_running=event.pending_message_id is not None)
        return TurnUpdate(TurnAction.IGNORE)

    def fail(self, submission_id: str) -> FailureRecovery:
        submission = self._submission
        if self._closed or submission is None or submission.submission_id != submission_id:
            return FailureRecovery.IGNORE
        self._submission = None
        return FailureRecovery.RESTORE_SNAPSHOT if submission.acknowledged else FailureRecovery.PRESERVE_COMPOSER

    def stop_disposition(self) -> StopDisposition:
        if self._closed:
            return StopDisposition.NO_THREAD
        if self._submission is not None and not self._submission.acknowledged:
            return StopDisposition.PREPARING
        if self._thread_id is None:
            return StopDisposition.NO_THREAD
        return StopDisposition.PAUSE

    def mark_paused(self, thread_id: int) -> None:
        if not self._closed:
            self._paused_thread_ids.add(thread_id)

    def shutdown(self) -> None:
        self._closed = True
        self._submission = None

    def _event_belongs_to_current_stream(self, event: AgentHarnessStreamEvent) -> bool:
        submission_id = event.client_submission_id
        if submission_id is not None:
            return submission_id == self.active_submission_id
        event_thread_id = event.thread_id
        return event_thread_id is None or event_thread_id == self._thread_id

    def _route_attachment(self, event: AgentHarnessStreamEvent) -> TurnUpdate:
        submission = self._submission
        if submission is None or submission.acknowledged or event.client_submission_id != submission.submission_id:
            return TurnUpdate(TurnAction.IGNORE)
        progress = event.attachment_import
        if progress is None or not 0 <= progress.source_index < submission.attachment_count:
            return TurnUpdate(TurnAction.IGNORE)
        return TurnUpdate(TurnAction.ATTACHMENT, attachment_index=progress.source_index)

    def _route_snapshot(self, event: AgentHarnessStreamEvent) -> TurnUpdate:
        snapshot = event.snapshot
        assert snapshot is not None
        thread_id = snapshot.thread.id
        self._thread_id = thread_id
        if event.is_final:
            self._submission = None
            self._paused_thread_ids.discard(thread_id)
            return TurnUpdate(TurnAction.FINAL_SNAPSHOT)
        acknowledged = False
        submission = self._submission
        if (
            submission is not None
            and not submission.acknowledged
            and event.client_submission_id == submission.submission_id
        ):
            submission.acknowledged = True
            acknowledged = True
        self._paused_thread_ids.discard(thread_id)
        return TurnUpdate(TurnAction.SNAPSHOT, acknowledge_composer=acknowledged)
