"""Classify Harness turn events without depending on Qt or service execution."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from ...services.agent.contracts import AttachmentImportEvent, SubmissionEvent, TurnSnapshot


class TurnAction(Enum):
    IGNORE = "ignore"
    ATTACHMENT = "attachment"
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

    def route(self, event: SubmissionEvent) -> TurnUpdate:
        if self._closed or event.client_submission_id != self.active_submission_id:
            return TurnUpdate(TurnAction.IGNORE)
        if self._thread_id is None:
            self._thread_id = event.thread_id
        if event.thread_id in self._paused_thread_ids and not event.is_final:
            return TurnUpdate(TurnAction.IGNORE)
        if isinstance(event, AttachmentImportEvent):
            return self._route_attachment(event)
        if isinstance(event, TurnSnapshot):
            return self._route_snapshot(event)
        return TurnUpdate(TurnAction.LIVE_EVENT, activate_running=True)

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

    def _route_attachment(self, event: AttachmentImportEvent) -> TurnUpdate:
        submission = self._submission
        index = event.attachment_import.source_index
        if submission is None or submission.acknowledged or not 0 <= index < submission.attachment_count:
            return TurnUpdate(TurnAction.IGNORE)
        return TurnUpdate(TurnAction.ATTACHMENT, attachment_index=index)

    def _route_snapshot(self, event: TurnSnapshot) -> TurnUpdate:
        thread_id = event.thread_id
        self._thread_id = thread_id
        if event.is_final:
            self._submission = None
            self._paused_thread_ids.discard(thread_id)
            return TurnUpdate(TurnAction.FINAL_SNAPSHOT)
        acknowledged = False
        submission = self._submission
        if submission is not None and not submission.acknowledged:
            submission.acknowledged = True
            acknowledged = True
        self._paused_thread_ids.discard(thread_id)
        return TurnUpdate(TurnAction.SNAPSHOT, acknowledge_composer=acknowledged)
