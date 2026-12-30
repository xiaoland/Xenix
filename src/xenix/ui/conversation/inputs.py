"""Conversation input state, independent of the visible window and the executor."""

from __future__ import annotations

from dataclasses import dataclass, field
from threading import Event
from typing import TYPE_CHECKING

from ...services.agent.source_attachments import SourceAttachmentInput
from ...services.dataset_contracts import DatasetAttachmentInput
from .turn_controller import ConversationTurnController, FailureRecovery

if TYPE_CHECKING:
    from ...consumer_gateway import ConsumerTurn
    from ...services.agent.contracts import SubmitUserTurnInput
    from ..chatbot import ComposerAttachmentState

type DraftAttachment = SourceAttachmentInput | DatasetAttachmentInput


@dataclass
class Submission:
    input: SubmitUserTurnInput
    steering: bool = False
    holding_draft: bool = False
    failure: str = ""
    stopped: bool = False
    turn: ConsumerTurn | None = None

    @property
    def paths(self) -> list[str]:
        return [source.file_path for source in self.input.source_attachments]

    @property
    def edit_message_id(self) -> int | None:
        return self.input.replacement.message_id if self.input.replacement is not None else None


@dataclass
class ThreadInput:
    """One thread owns one active turn and its draft. Edits precede steering, then normal messages.

    Failed entries stay available to restore. Pause holds the queue until an explicit resume.
    A queued edit needs the originating view to confirm the live history before it can run.
    """

    controller: ConversationTurnController = field(default_factory=ConversationTurnController)
    waiting: list[Submission] = field(default_factory=list)
    active: Submission | None = None
    steer_requested: Event = field(default_factory=Event)
    paused: bool = False
    project_id: int | None = None
    draft_text: str = ""
    draft_model: str = ""
    draft_states: tuple[ComposerAttachmentState, ...] = ()
    draft_records: dict[str, DraftAttachment] = field(default_factory=dict)

    @property
    def can_submit_draft(self) -> bool:
        return self.active is None and not any(not item.failure for item in self.waiting)

    def enqueue(self, entry: Submission) -> None:
        index = next((
            i for i, item in enumerate(self.waiting)
            if item.edit_message_id is None and (entry.edit_message_id is not None or entry.steering and not item.steering)
        ), len(self.waiting))
        self.waiting.insert(index, entry)
        self._sync_steering()

    def take_next(self, *, selected: bool) -> Submission | None:
        if self.paused or self.active is not None:
            return None
        entry = next((item for item in self.waiting if not item.failure), None)
        if entry is None or (entry.edit_message_id is not None and not selected):
            return None
        self.waiting.remove(entry)
        self._sync_steering()
        return entry

    def remove(self, submission_id: str) -> None:
        self.waiting = [item for item in self.waiting if item.input.client_submission_id != submission_id]
        self._sync_steering()

    def set_paused(self, paused: bool) -> None:
        """Resume queue dispatch only. Sampling resumes when the next new user message is committed."""
        self.paused = paused
        self._sync_steering()

    def _sync_steering(self) -> None:
        if not self.paused and any(item.steering and not item.failure for item in self.waiting):
            self.steer_requested.set()
        else:
            self.steer_requested.clear()

    def fail(self, submission_id: str, reason: str, *, hosted: bool) -> FailureRecovery:
        recovery = self.controller.fail(submission_id)
        if recovery is FailureRecovery.IGNORE:
            return recovery
        if hosted:
            self.set_paused(True)
        entry = self.active
        if recovery is FailureRecovery.PRESERVE_COMPOSER and entry and not entry.holding_draft:
            entry.failure = reason
            self.waiting.append(entry)
        return recovery

    def leave_view(self, text: str, states: tuple[ComposerAttachmentState, ...], model: str) -> None:
        """A sent draft belongs to its turn. A later failure returns it to this queue exactly once."""
        if self.active and self.active.holding_draft:
            self.active.holding_draft = False
            self.draft_text = ""
            self.draft_states = ()
            self.draft_records.clear()
        else:
            self.draft_text, self.draft_states, self.draft_model = text, states, model


class ConversationInputs:
    """Turn ownership survives navigation. New analyses have one draft per originating project."""

    def __init__(self) -> None:
        self.current = ThreadInput()
        self.threads: dict[int, ThreadInput] = {}
        self._drafts: dict[int | None, ThreadInput] = {None: self.current}
        self._origin: int | None = None
        self._submissions: dict[str, ThreadInput] = {}

    def select(self, thread_id: int | None, project_id: int | None) -> ThreadInput:
        if thread_id is None:
            self._origin = project_id
            if project_id not in self._drafts:
                self._drafts[project_id] = ThreadInput()
            self.current = self._drafts[project_id]
        else:
            if thread_id not in self.threads:
                lane = ThreadInput()
                lane.controller.select_thread(thread_id)
                self.threads[thread_id] = lane
            self.current = self.threads[thread_id]
        self.current.project_id = project_id
        return self.current

    def promote_draft(self, thread_id: int) -> None:
        self._drafts.pop(self._origin)
        self.current.controller.select_thread(thread_id)
        self.threads[thread_id] = self.current

    def begin(self, lane: ThreadInput, entry: Submission) -> bool:
        key = entry.input.client_submission_id
        assert key is not None
        if not lane.controller.begin(key, len(entry.paths)):
            return False
        lane.active = entry
        self._submissions[key] = lane
        entry.input.thread_id = lane.controller.thread_id
        return True

    def owner(self, submission_id: str) -> ThreadInput | None:
        return self._submissions.get(submission_id)

    def finish(self, submission_id: str) -> None:
        lane = self._submissions.pop(submission_id)
        lane.active = None

    def forget(self, thread_id: int) -> None:
        lane = self.threads.pop(thread_id, None)
        if lane is not None:
            key = lane.controller.active_submission_id
            if key is not None:
                self._submissions.pop(key, None)
            lane.controller.shutdown()

    def shutdown(self) -> None:
        for thread_id in tuple(self.threads):
            self.forget(thread_id)
        self._drafts.clear()
        self.current.active = None
        self.current.waiting.clear()
