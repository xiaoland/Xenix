from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from ...config import AppPaths
from ...exceptions import ValidationError, report_exception
from ..job_scheduler import JobDependency, JobInterrupted
from ..knowledge_canonical import CanonicalIdentity
from ..knowledge_content_store import (
    CANONICAL_SCHEMA_VERSION,
    CanonicalBundleIdentity,
    KnowledgeContentStore,
    StoredCanonicalBundle,
)
from ..knowledge_import_worker import (
    KnowledgeImportWorkerCancelled,
    KnowledgeImportWorkerCrashed,
    KnowledgeImportWorkerLaunchFailed,
    KnowledgeImportWorkerRequest,
    KnowledgeImportWorkerResult,
    KnowledgeImportWorkerRunner,
    KnowledgeImportWorkerTimedOut,
)
from ..knowledge_ocr_preparation import KnowledgeOcrPreparation
from ..storage.models import (
    JobStatus,
    KnowledgeCanonicalGenerationRow,
    KnowledgeDocumentRow,
    utc_now,
)
from .attempts import ImportAttempts
from .errors import SAFE_IMPORT_ERRORS, ImportCancelled
from .snapshot import SourceSnapshots

if TYPE_CHECKING:
    from ..job_scheduler import JobScheduler


LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class CanonicalPublisher:
    """Verify the worker receipt, commit a complete generation, then notify derivation."""

    _attempts: ImportAttempts
    _store: KnowledgeContentStore
    _canonical_ready_notifier: Callable[[int, int, int | None], object] | None

    def publish(self, identity: CanonicalIdentity, result: KnowledgeImportWorkerResult) -> None:
        import_id = identity.import_id
        if result.status != "succeeded":
            error_code = result.error_code or "knowledge_import_failed"
            raise ValidationError(
                SAFE_IMPORT_ERRORS.get(
                    error_code,
                    SAFE_IMPORT_ERRORS["knowledge_import_failed"],
                ),
                error_code=error_code,
                retryable=result.retryable,
            )
        if (
            result.canonical_generation_id != identity.canonical_generation_id
            or result.media_type != identity.media_type
            or result.envelope_sha256 is None
            or result.content_ir_sha256 is None
            or result.staged_relative_path is None
        ):
            raise ValidationError(
                SAFE_IMPORT_ERRORS["knowledge_canonical_integrity_failed"],
                error_code="knowledge_canonical_integrity_failed",
            )
        self._attempts.raise_if_cancelled(import_id)
        self._attempts.advance(import_id, status="running", phase="publishing_canonical")
        self._attempts.log_event(
            import_id,
            phase="publishing_canonical",
            event_code="canonical_publish_started",
        )
        bundle = self._store.publish_staged_canonical_bundle(
            result.staged_relative_path,
            import_id=import_id,
            expected_envelope_sha256=result.envelope_sha256,
            expected_content_ir_sha256=result.content_ir_sha256,
            expected_identity=CanonicalBundleIdentity(
                document_id=identity.document_id,
                import_id=identity.import_id,
                canonical_generation_id=identity.canonical_generation_id,
                source_artifact_id=identity.source_artifact_id,
                library_id=identity.library_id,
                source_sha256=identity.source_sha256,
                source_format=identity.source_format,
            ),
        )
        stored = bundle.stored

        self._commit_generation(identity, result, stored)

    def _commit_generation(
        self, identity: CanonicalIdentity, result: KnowledgeImportWorkerResult, stored: StoredCanonicalBundle
    ) -> None:
        import_id = identity.import_id
        self._attempts.raise_if_cancelled(import_id)
        now = utc_now()
        try:
            with self._attempts.sessions() as session:
                row = self._attempts.repository.get_import(session, import_id)
                if row is None:
                    return
                if row.cancel_requested:
                    self._attempts.mark_cancelled(row, session)
                    return
                existing = self._attempts.repository.get_document_by_source_sha256(
                    session,
                    library_id=row.library_id,
                    source_sha256=identity.source_sha256,
                )
                if existing is not None:
                    self._attempts.reuse_document(session, row, existing)
                    self._attempts.log_event(
                        import_id,
                        phase="completed",
                        event_code="document_reused",
                    )
                    return
                document, generation = self._new_generation(session, identity, result, stored)
                row.status = "canonical_ready"
                row.phase = "completed"
                row.document_id = document.id
                row.canonical_generation_id = generation.id
                row.envelope_sha256 = stored.envelope_sha256
                row.content_ir_sha256 = stored.content_ir_sha256
                row.error_code = None
                row.error_summary = None
                row.retryable = False
                row.updated_at = now
                self._attempts.repository.save_import(session, row)
                session.commit()
        except IntegrityError:
            self._attempts.converge_duplicate(import_id)
            return
        self._attempts.log_event(import_id, phase="completed", event_code="import_completed")
        if self._canonical_ready_notifier is not None:
            try:
                self._canonical_ready_notifier(document.id, generation.id, import_id)
            except Exception as exc:
                report_exception(exc)
                # Canonical publication is already authoritative.  The independent
                # derivation service recovers a missing event from current generations.
                LOGGER.warning(
                    "Knowledge derivation notification deferred to startup recovery",
                    extra={"event_name": "knowledge.derivation.notification_deferred"},
                )

    def _new_generation(
        self,
        session: Session,
        identity: CanonicalIdentity,
        result: KnowledgeImportWorkerResult,
        stored: StoredCanonicalBundle,
    ) -> tuple[KnowledgeDocumentRow, KnowledgeCanonicalGenerationRow]:
        generation_id = identity.canonical_generation_id
        document = KnowledgeDocumentRow(
            id=identity.document_id,
            library_id=identity.library_id,
            title=identity.title,
            source_artifact_id=identity.source_artifact_id,
            source_sha256=identity.source_sha256,
            source_format=identity.source_format,
            canonical_path=None,
            canonical_generation_id=generation_id,
            retrieval_generation_id=None,
            retrieval_status="pending",
        )
        document = self._attempts.repository.create_document(session, document)
        generation = KnowledgeCanonicalGenerationRow(
            id=generation_id,
            document_id=document.id,
            import_id=identity.import_id,
            source_artifact_id=document.source_artifact_id,
            library_id=document.library_id,
            source_sha256=identity.source_sha256,
            source_format=identity.source_format,
            media_type=identity.media_type,
            display_name=identity.display_name,
            envelope_sha256=stored.envelope_sha256,
            content_ir_sha256=stored.content_ir_sha256,
            relative_path=stored.relative_path,
            schema_version=CANONICAL_SCHEMA_VERSION,
            pipeline_payload=dict(result.pipeline),
            warnings_payload=list(result.warnings),
            compatibility_state="verified",
        )
        self._attempts.repository.create_canonical_generation(session, generation)
        return document, generation


@dataclass(frozen=True)
class ImportPipeline:
    """Process one attempt, yielding an OCR dependency or a terminal import state."""

    _paths: AppPaths
    _attempts: ImportAttempts
    snapshots: SourceSnapshots
    publisher: CanonicalPublisher
    _worker_runner: KnowledgeImportWorkerRunner
    _stop: threading.Event
    _scheduler: JobScheduler | None
    ocr_preparation: KnowledgeOcrPreparation | None

    def process(self, import_id: int, dependency: JobDependency | None) -> JobDependency | None:
        if dependency is not None and self.ocr_preparation is not None:
            self._attempts.raise_if_cancelled(import_id)
            outcome = self.ocr_preparation.result(dependency, import_id)
            if isinstance(outcome, JobDependency):
                return outcome
            if outcome.status is not JobStatus.SUCCEEDED:
                self._attempts.take_password(import_id)
                code = outcome.error_summary or "knowledge_ocr_cancelled"
                self._attempts.record_failure(
                    import_id, ValidationError("OCR unavailable.", error_code=code, retryable=True)
                )
                return None
        password = self._attempts.take_password(import_id)
        prepared = self.snapshots.prepare(import_id)
        if prepared is None:
            return None
        source_path, identity = prepared
        request = KnowledgeImportWorkerRequest(
            paths=self._paths,
            import_id=import_id,
            source_path=str(source_path),
            expected_source_sha256=identity.source_sha256,
            expected_source_format=identity.source_format,
            expected_media_type=identity.media_type,
            identity=identity,
            password=password,
            automatic_ocr=self.ocr_preparation is not None,
        )
        result = self._run_worker(request)
        if result is None:
            return None
        if self.ocr_preparation is not None and (
            result.status == "ocr_required" or result.error_code == "knowledge_ocr_initialize_failed"
        ):
            self._attempts.raise_if_cancelled(import_id)
            if dependency is not None:
                raise ValidationError(
                    "OCR is still unavailable after preparation.",
                    error_code="knowledge_ocr_setup_failed",
                    retryable=True,
                )
            pending = self.ocr_preparation.require(import_id)
            self._attempts.remember_password(import_id, password)
            self._attempts.advance(import_id, status="running", phase="waiting_for_ocr")
            return pending
        self.publisher.publish(identity, result)
        return None

    def _run_worker(self, request: KnowledgeImportWorkerRequest) -> KnowledgeImportWorkerResult | None:
        import_id = request.import_id
        scheduler = self._scheduler
        try:
            return self._worker_runner.run(
                request,
                is_cancelled=lambda: (
                    self._stop.is_set()
                    or (scheduler is not None and scheduler.stopping)
                    or self._attempts.cancel_requested(import_id)
                ),
                on_event=lambda event: self._attempts.handle_worker_event(import_id, event),
            )
        except KnowledgeImportWorkerCancelled:
            if scheduler is not None and scheduler.stopping:
                raise JobInterrupted from None
            if self._stop.is_set() and not self._attempts.cancel_requested(import_id):
                self._attempts.advance(import_id, status="queued", phase="queued")
                self._attempts.log_event(
                    import_id,
                    phase="queued",
                    event_code="worker_interrupted_for_shutdown",
                    level="warning",
                )
                return None
            self._attempts.mark_import_cancelled(import_id)
            raise ImportCancelled from None
        except KnowledgeImportWorkerCrashed as exc:
            raise ValidationError(
                SAFE_IMPORT_ERRORS["knowledge_import_worker_crashed"],
                error_code="knowledge_import_worker_crashed",
                retryable=True,
            ) from exc
        except KnowledgeImportWorkerLaunchFailed as exc:
            raise ValidationError(
                SAFE_IMPORT_ERRORS["knowledge_import_worker_launch_failed"],
                error_code="knowledge_import_worker_launch_failed",
                retryable=True,
            ) from exc
        except KnowledgeImportWorkerTimedOut as exc:
            raise ValidationError(
                SAFE_IMPORT_ERRORS["knowledge_import_worker_timed_out"],
                error_code="knowledge_import_worker_timed_out",
                retryable=True,
            ) from exc
