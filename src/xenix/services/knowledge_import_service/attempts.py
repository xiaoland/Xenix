from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy.orm import sessionmaker
from sqlmodel import Session

from ...exceptions import ValidationError, report_exception
from ..knowledge_import_contracts import (
    TERMINAL_IMPORT_STATUSES,
    ImportCompletion,
)
from ..knowledge_import_worker import (
    KnowledgeImportWorkerEvent,
)
from ..knowledge_task_logs import KnowledgeTaskLogStore
from ..storage.models import (
    KnowledgeDocumentRow,
    KnowledgeImportRow,
    utc_now,
)
from ..storage.repositories import KnowledgeRepository
from .errors import SAFE_IMPORT_ERRORS, ImportCancelled

if TYPE_CHECKING:
    pass

LOGGER = logging.getLogger(__name__)


class ImportAttempts:
    """Own import transitions, one-use credentials and task events across worker restarts."""

    def __init__(
        self, session_factory: sessionmaker[Session], repository: KnowledgeRepository, logs: KnowledgeTaskLogStore
    ) -> None:
        self.sessions = session_factory
        self.repository = repository
        self._task_logs = logs
        self._passwords: dict[int, str] = {}
        self._password_lock = threading.Lock()
        self._source_paths: dict[int, Path] = {}
        self._source_path_lock = threading.Lock()

    def clear_secrets(self) -> None:
        with self._password_lock:
            self._passwords.clear()
        with self._source_path_lock:
            self._source_paths.clear()

    def cancel_import(self, import_id: int) -> bool:
        with self.sessions() as session:
            row = self.repository.get_import(session, import_id)
            if row is None or row.status in TERMINAL_IMPORT_STATUSES:
                return False
            row.cancel_requested = True
            if row.status == "queued":
                row.status = "cancelled"
                row.phase = "cancelled"
                row.error_code = "knowledge_import_cancelled"
                row.error_summary = SAFE_IMPORT_ERRORS["knowledge_import_cancelled"]
                row.retryable = True
            row.updated_at = utc_now()
            self.repository.save_import(session, row)
            session.commit()
            self.log_event(
                import_id,
                phase="cancelled" if row.status == "cancelled" else row.phase,
                event_code="cancellation_requested",
                level="warning",
            )
            return True

    def advance(self, import_id: int, *, status: str, phase: str) -> bool:
        with self.sessions() as session:
            row = self.repository.get_import(session, import_id)
            if row is None or row.status in TERMINAL_IMPORT_STATUSES:
                return False
            row.status = status
            row.phase = phase
            row.updated_at = utc_now()
            self.repository.save_import(session, row)
            session.commit()
            return True

    def handle_worker_event(
        self,
        import_id: int,
        event: KnowledgeImportWorkerEvent,
    ) -> None:
        if event.phase in {
            "normalizing",
            "routing",
            "parsing",
            "canonicalizing",
            "staging_canonical",
        }:
            self.advance(import_id, status="running", phase=event.phase)
        self.log_event(
            import_id,
            phase=event.phase,
            event_code=event.event_code,
            level=event.level,
        )

    def log_event(
        self,
        import_id: int,
        *,
        phase: str,
        event_code: str,
        level: str = "info",
    ) -> None:
        try:
            self._task_logs.append(
                import_id,
                phase=phase,
                event_code=event_code,
                level=level,
            )
        except Exception as exc:
            report_exception(exc)
            LOGGER.warning(
                "Knowledge import task event could not be persisted",
                extra={"event_name": "knowledge.import.task_log_failed"},
            )

    def cancel_requested(self, import_id: int) -> bool:
        with self.sessions() as session:
            row = self.repository.get_import(session, import_id)
            return bool(row is None or row.cancel_requested or row.status == "cancelled")

    def mark_import_cancelled(self, import_id: int) -> None:
        with self.sessions() as session:
            row = self.repository.get_import(session, import_id)
            if row is None or row.status in ImportCompletion:
                return
            self.mark_cancelled(row, session)
        self.log_event(
            import_id,
            phase="cancelled",
            event_code="import_cancelled",
            level="warning",
        )

    def raise_if_cancelled(self, import_id: int) -> None:
        with self.sessions() as session:
            row = self.repository.get_import(session, import_id)
            if row is not None and row.cancel_requested:
                self.mark_cancelled(row, session)
                raise ImportCancelled

    def mark_cancelled(self, row: KnowledgeImportRow, session: Session) -> None:
        self.take_password(row.id)
        row.status = "cancelled"
        row.phase = "cancelled"
        row.error_code = "knowledge_import_cancelled"
        row.error_summary = SAFE_IMPORT_ERRORS["knowledge_import_cancelled"]
        row.retryable = True
        row.updated_at = utc_now()
        self.repository.save_import(session, row)
        session.commit()

    def record_failure(self, import_id: int, exc: Exception) -> None:
        code = getattr(exc, "error_code", None)
        if not isinstance(code, str) or not code:
            code = "knowledge_import_failed"
        needs_attention = code in {
            "knowledge_password_required",
            "knowledge_password_invalid",
            "knowledge_source_reselection_required",
        }
        with self.sessions() as session:
            row = self.repository.get_import(session, import_id)
            if row is None or row.status in TERMINAL_IMPORT_STATUSES:
                return
            row.status = "needs_attention" if needs_attention else "failed"
            row.phase = "needs_attention" if needs_attention else "failed"
            row.error_code = code
            row.error_summary = SAFE_IMPORT_ERRORS.get(code, SAFE_IMPORT_ERRORS["knowledge_import_failed"])
            row.retryable = bool(getattr(exc, "retryable", False) or needs_attention)
            row.updated_at = utc_now()
            self.repository.save_import(session, row)
            session.commit()
        self.log_event(
            import_id,
            phase="needs_attention" if needs_attention else "failed",
            event_code=code,
            level="warning" if needs_attention else "error",
        )

    def converge_duplicate(self, import_id: int) -> None:
        with self.sessions() as session:
            row = self.repository.get_import(session, import_id)
            if row is None or not row.source_sha256:
                return
            existing = self.repository.get_document_by_source_sha256(
                session,
                library_id=row.library_id,
                source_sha256=row.source_sha256,
            )
            if existing is None:
                raise ValidationError("Concurrent Knowledge publication did not converge.")
            self.reuse_document(session, row, existing)
        self.log_event(
            import_id,
            phase="completed",
            event_code="document_reused",
        )

    def reuse_document(self, session: Session, row: KnowledgeImportRow, existing: KnowledgeDocumentRow) -> None:
        """Settle the same reuse outcome at snapshot, publication or uniqueness conflict."""
        # Query before changing the document key: autoflush would persist the old attempt number.
        row.attempt_number = self.next_attempt_number(
            session,
            planned_document_id=existing.id,
            excluding_import_id=row.id,
        )
        row.planned_document_id = existing.id
        row.status = "reused"
        row.phase = "completed"
        row.document_id = existing.id
        row.canonical_generation_id = existing.canonical_generation_id
        row.source_artifact_id = existing.source_artifact_id
        row.reused_existing = True
        row.updated_at = utc_now()
        self.repository.save_import(session, row)
        session.commit()

    def next_attempt_number(
        self,
        session: Session,
        *,
        planned_document_id: int,
        excluding_import_id: int | None = None,
    ) -> int:
        return (
            self.repository.max_attempt_number(
                session,
                planned_document_id=planned_document_id,
                excluding_import_id=excluding_import_id,
            )
            + 1
        )

    def remember_password(self, import_id: int, password: str | None) -> None:
        if password:
            with self._password_lock:
                self._passwords[import_id] = password

    def take_password(self, import_id: int) -> str | None:
        with self._password_lock:
            return self._passwords.pop(import_id, None)

    def remember_source_path(self, import_id: int, source_path: Path) -> None:
        with self._source_path_lock:
            self._source_paths[import_id] = source_path

    def take_source_path(self, import_id: int) -> Path | None:
        with self._source_path_lock:
            return self._source_paths.pop(import_id, None)
