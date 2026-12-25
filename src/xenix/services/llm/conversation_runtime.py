from __future__ import annotations

import logging
import threading

from sqlalchemy.orm import sessionmaker
from sqlmodel import Session

from ...exceptions import NotFoundError, ValidationError, report_exception
from ...observability import (
    LLMUsageObservability,
    LLMUsageObservation,
)
from ..storage.repositories import ConversationRepository
from .conversation_models import (
    ConversationSnapshot,
    SubmissionClaim,
    ThreadPausedError,
    _ThreadControl,
)
from .service import LLMService

LOGGER = logging.getLogger(__name__)


class ConversationRuntime:
    """Shared by canonical writes, title updates and sampling for one conversation service.

    Acquire pending_lock before a thread gate when both are needed. Provider and tool
    calls run outside both. Runtime pause is cleared by a committed new user message.
    """

    def __init__(self, sessions: sessionmaker[Session], llm: LLMService | None, usage: LLMUsageObservability) -> None:
        self.sessions = sessions
        self.llm = llm
        self.usage = usage
        self.repository = ConversationRepository()
        self.pending_lock = threading.RLock()
        self._thread_controls: dict[int, _ThreadControl] = {}
        self._gates_lock = threading.Lock()
        self._thread_gates: dict[int, threading.RLock] = {}

    def gate(self, thread_id: int) -> threading.RLock:
        with self._gates_lock:
            return self._thread_gates.setdefault(thread_id, threading.RLock())

    def forget_thread_locked(self, thread_id: int) -> None:
        self._thread_controls.pop(thread_id, None)

    def control_locked(self, thread_id: int) -> _ThreadControl:
        return self._thread_controls.setdefault(thread_id, _ThreadControl())

    def has_submission_locked(self, thread_id: int) -> bool:
        control = self._thread_controls.get(thread_id)
        return control is not None and control.submission is not None

    def release_submission(self, claim: SubmissionClaim) -> None:
        """An old completion cannot release a later claim or recreate a deleted thread's state."""
        if claim.thread_id is None:
            return
        with self.pending_lock:
            control = self._thread_controls.get(claim.thread_id)
            if control is not None and control.submission is claim:
                control.submission = None

    def require_active(self, thread_id: int) -> None:
        """Check metadata request admission and response delivery against the same pause."""
        with self.pending_lock, self.gate(thread_id):
            if self.control_locked(thread_id).paused:
                raise ThreadPausedError(thread_id)

    def snapshot(self, thread_id: int) -> ConversationSnapshot:
        with self.sessions() as session:
            return self.read_snapshot(session, thread_id)

    def read_snapshot(self, session: Session, thread_id: int) -> ConversationSnapshot:
        """Read metadata and ordered history in the caller's transaction."""
        thread = self.repository.get_thread(session, thread_id)
        if thread is None:
            raise NotFoundError(f"Conversation Thread '{thread_id}' was not found.")
        return ConversationSnapshot(
            thread=thread,
            messages=self.repository.list_messages(session, thread_id),
            compactions=self.repository.list_compactions(session, thread_id),
        )

    def record_usage(self, observation: LLMUsageObservation) -> None:
        try:
            self.usage.record_llm_usage(observation)
        except Exception as exc:
            report_exception(exc)
            LOGGER.warning("LLM usage observability write failed: %s", exc.__class__.__name__)

    def require_llm_service(self) -> LLMService:
        if self.llm is None:
            raise ValidationError("LLM Conversation Service has no model gateway.")
        return self.llm
