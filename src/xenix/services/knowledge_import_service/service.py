from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlmodel import select

from ...config import AppPaths
from ...exceptions import ValidationError, report_exception
from ..artifact_service import ArtifactService
from ..job_scheduler import JobDependency, JobInterrupted
from ..knowledge_canonical import CanonicalIdentity
from ..knowledge_content_store import (
    CANONICAL_SCHEMA_VERSION,
    CanonicalBundleIdentity,
    KnowledgeContentStore,
)
from ..knowledge_formats import SUPPORTED_KNOWLEDGE_SUFFIXES
from ..knowledge_import_storage_maintenance import (
    KnowledgeImportStorageMaintenance,
    KnowledgeImportStorageMaintenanceError,
)
from ..knowledge_import_worker import (
    KnowledgeImportWorkerCancelled,
    KnowledgeImportWorkerCrashed,
    KnowledgeImportWorkerEvent,
    KnowledgeImportWorkerLaunchFailed,
    KnowledgeImportWorkerRequest,
    KnowledgeImportWorkerRunner,
    KnowledgeImportWorkerTimedOut,
    LocalKnowledgeImportWorkerRunner,
)
from ..knowledge_ocr_preparation import KnowledgeOcrPreparation
from ..knowledge_pipeline import MAX_SOURCE_BYTES, FileProbe, FileProbeResult
from ..knowledge_task_logs import KnowledgeTaskLogEntry, KnowledgeTaskLogStore
from ..storage.identity import reserve_ids
from ..storage.layout import knowledge_root
from ..storage.models import (
    ArtifactRow,
    JobDomain,
    JobStatus,
    KnowledgeCanonicalGenerationRow,
    KnowledgeDocumentRow,
    KnowledgeImportRow,
    utc_now,
)
from ..storage.repositories import KnowledgeRepository
from ..knowledge_import_contracts import (
    TERMINAL_IMPORT_STATUSES,
    UNSUCCESSFUL_IMPORT_STATUSES,
    ImportCompletion,
    KnowledgeImportReceipt,
    KnowledgeImportResult,
    KnowledgeImportView,
)
from .errors import SAFE_IMPORT_ERRORS, ImportCancelled
from .snapshot import is_current_source_cas_reference, prepare_source_snapshot

if TYPE_CHECKING:
    from ..job_scheduler import JobScheduler
    from ..paddle_ocr import PaddleOcrDeploymentService

_STOP = object()
LOGGER = logging.getLogger(__name__)


class KnowledgeImportService:
    """Own durable import admission, serialized execution, recovery, and shutdown."""

    def __init__(
        self,
        *,
        paths: AppPaths,
        session_factory: sessionmaker,
        artifact_service: ArtifactService,
        knowledge_repository: KnowledgeRepository,
        worker_runner: KnowledgeImportWorkerRunner | None = None,
        canonical_ready_notifier: Callable[[int, int, int | None], object] | None = None,
        corpus_changed_notifier: Callable[[str], object] | None = None,
        start_worker: bool = True,
        scheduler: JobScheduler | None = None,
        automatic_ocr: PaddleOcrDeploymentService | None = None,
    ) -> None:
        self._paths = paths
        self._session_factory = session_factory
        self._artifacts = artifact_service
        self._knowledge_repo = knowledge_repository
        self._store = KnowledgeContentStore(paths)
        self._task_logs = KnowledgeTaskLogStore(paths)
        self._probe = FileProbe()
        self._worker_runner = worker_runner or LocalKnowledgeImportWorkerRunner()
        self._canonical_ready_notifier = canonical_ready_notifier
        self._corpus_changed_notifier = corpus_changed_notifier
        self._scheduler = scheduler
        self.ocr_preparation: KnowledgeOcrPreparation | None = None
        if automatic_ocr is not None:
            if scheduler is None:
                raise ValueError("Automatic OCR requires the job scheduler.")
            self.ocr_preparation = KnowledgeOcrPreparation(
                scheduler, session_factory, automatic_ocr, self.retry_import,
            )
            scheduler.register_handler(self.ocr_preparation)
        self._queue: queue.Queue[int | object] = queue.Queue()
        self._passwords: dict[int, str] = {}
        self._password_lock = threading.Lock()
        self._source_paths: dict[int, Path] = {}
        self._source_path_lock = threading.Lock()
        self._mutation_lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.cleanup_storage_orphans()
        if scheduler is None:
            pending = self.recover_pending()
            if start_worker:
                self._thread = threading.Thread(
                    target=self._worker_main,
                    name="xenix-knowledge-import",
                    daemon=True,
                )
                self._thread.start()
                for import_id in pending:
                    self._queue.put(import_id)

    def enqueue_file(self, source_path: Path, *, password: str | None = None) -> KnowledgeImportReceipt:
        source = source_path.expanduser().resolve()
        if not source.is_file():
            raise ValidationError("Knowledge source must be an existing local file.")
        suffix = source.suffix.casefold()
        if suffix not in SUPPORTED_KNOWLEDGE_SUFFIXES:
            raise ValidationError(
                self._probe.supported_formats_message,
                error_code="knowledge_format_unsupported",
            )
        size = source.stat().st_size
        if size <= 0 or size > MAX_SOURCE_BYTES:
            raise ValidationError(
                "Knowledge source size is outside the supported range.",
                error_code="knowledge_source_size_unsupported",
            )
        import_id = reserve_ids(self._session_factory)[0]
        planned_document_id = reserve_ids(self._session_factory)[0]
        with self._session_factory() as session:
            row = KnowledgeImportRow(
                id=import_id,
                library_id="global",
                original_file_name=source.name,
                source_format="jpeg" if suffix in {".jpg", ".jpeg"} else suffix.lstrip("."),
                source_sha256=None,
                status="queued",
                phase="snapshot",
                attempt_number=1,
                planned_document_id=planned_document_id,
                source_artifact_id=None,
                retryable=False,
            )
            self._knowledge_repo.save_import(session, row)
            session.commit()
        self._remember_source_path(import_id, source)
        self._remember_password(import_id, password)
        self._log_event(import_id, phase="queued", event_code="import_queued")
        self._submit(import_id)
        return KnowledgeImportReceipt(import_id, "queued", False)

    def import_file(
        self,
        source_path: Path,
        *,
        password: str | None = None,
        timeout: float = 900.0,
    ) -> KnowledgeImportResult:
        """提交并等待规范内容。需要在超时后继续跟踪时，请先 enqueue_file 保存 import_id。"""
        receipt = self.enqueue_file(source_path, password=password)
        return self.wait_for_import(receipt.import_id, timeout=timeout)

    def wait_for_import(
        self,
        import_id: int,
        *,
        timeout: float = 900.0,
    ) -> KnowledgeImportResult:
        """等待规范内容，返回 canonical_ready、reused 或 retrieval_ready 的回执，不等待检索派生。

        超时抛出 TimeoutError，原任务继续，可使用同一 import_id 再次等待。
        未找到、failed、needs_attention 或 cancelled 抛出 ValidationError。仅在 retryable 时用 retry_import。
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = self._completed_result(import_id)
            if result is not None:
                return result
            time.sleep(0.02)
        raise TimeoutError("Knowledge import did not finish within the local timeout.")

    def retry_import(
        self,
        import_id: int,
        *,
        password: str | None = None,
        source_path: Path | None = None,
    ) -> KnowledgeImportReceipt:
        with self._mutation_lock, self._session_factory() as session:
            previous = self._knowledge_repo.get_import(session, import_id)
            if previous is None:
                raise ValidationError("Knowledge import attempt was not found.")
            if previous.status not in UNSUCCESSFUL_IMPORT_STATUSES or not previous.retryable:
                raise ValidationError(
                    "Knowledge import attempt is not retryable.",
                    error_code="knowledge_import_not_retryable",
                )
            existing_retry = self._knowledge_repo.get_import_retry_of(
                session, retry_of_id=previous.id,
            )
            if existing_retry is not None:
                return KnowledgeImportReceipt(
                    existing_retry.id,
                    existing_retry.status,
                    existing_retry.reused_existing,
                )

            artifact = (
                session.get(ArtifactRow, previous.source_artifact_id)
                if previous.source_artifact_id
                else None
            )
            reuse_snapshot = False
            if artifact is not None and previous.source_sha256:
                try:
                    self._store.verify_source_snapshot(
                        Path(artifact.absolute_path),
                        expected_sha256=previous.source_sha256,
                    )
                except ValidationError:
                    artifact = None
                else:
                    reuse_snapshot = True
            source_reference: Path | None = None
            if not reuse_snapshot:
                if source_path is None:
                    raise ValidationError(
                        "Select the source file again to retry this import.",
                        error_code="knowledge_source_reselection_required",
                        retryable=True,
                    )
                source_reference = source_path.expanduser().resolve()
                if (
                    not source_reference.is_file()
                    or source_reference.suffix.casefold()
                    not in SUPPORTED_KNOWLEDGE_SUFFIXES
                ):
                    raise ValidationError(
                        "The selected Knowledge source cannot be used for retry.",
                        error_code="knowledge_source_reselection_required",
                        retryable=True,
                    )
            latest_attempt = session.exec(
                select(KnowledgeImportRow.attempt_number)
                .where(KnowledgeImportRow.planned_document_id == previous.planned_document_id)
                .order_by(KnowledgeImportRow.attempt_number.desc())
            ).first()
            row = KnowledgeImportRow(
                library_id=previous.library_id,
                original_file_name=(
                    source_reference.name
                    if source_reference is not None
                    else previous.original_file_name
                ),
                source_format=(
                    (
                        "jpeg"
                        if source_reference is not None
                        and source_reference.suffix.casefold() in {".jpg", ".jpeg"}
                        else source_reference.suffix.casefold().lstrip(".")
                    )
                    if source_reference is not None
                    else previous.source_format
                ),
                source_sha256=previous.source_sha256 if reuse_snapshot else None,
                status="queued",
                phase="snapshot",
                attempt_number=int(latest_attempt or previous.attempt_number) + 1,
                retry_of=previous.id,
                planned_document_id=previous.planned_document_id,
                source_artifact_id=previous.source_artifact_id if reuse_snapshot else None,
                retryable=False,
            )
            self._knowledge_repo.save_import(session, row)
            session.commit()
            session.refresh(row)
        if source_reference is not None:
            self._remember_source_path(row.id, source_reference)
        self._remember_password(row.id, password)
        self._log_event(row.id, phase="queued", event_code="import_retry_queued")
        self._submit(row.id)
        return KnowledgeImportReceipt(row.id, row.status, False)

    def cancel_import(self, import_id: int) -> bool:
        if self._scheduler is not None:
            return self._scheduler.request_cancel(JobDomain.KNOWLEDGE, import_id)
        return self._cancel_import(import_id)

    def _cancel_import(self, import_id: int) -> bool:
        with self._session_factory() as session:
            row = self._knowledge_repo.get_import(session, import_id)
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
            self._knowledge_repo.save_import(session, row)
            session.commit()
            self._log_event(
                import_id,
                phase="cancelled" if row.status == "cancelled" else row.phase,
                event_code="cancellation_requested",
                level="warning",
            )
            return True

    def list_imports(self) -> list[KnowledgeImportView]:
        with self._session_factory() as session:
            rows = self._knowledge_repo.list_all_imports(session)
        return [
            KnowledgeImportView(
                import_id=row.id,
                file_name=row.original_file_name,
                source_format=row.source_format,
                status=row.status,
                phase=row.phase,
                attempt_number=row.attempt_number,
                document_id=row.document_id,
                canonical_generation_id=row.canonical_generation_id,
                reused_existing=row.reused_existing,
                error_code=row.error_code,
                error_summary=row.error_summary,
                retryable=row.retryable,
                cancel_requested=row.cancel_requested,
            )
            for row in rows
        ]

    def read_import_logs(self, import_id: int) -> tuple[KnowledgeTaskLogEntry, ...]:
        return self._task_logs.read(import_id)

    def shutdown(self, *, timeout: float = 15.0) -> None:
        if self._stop.is_set():
            return
        self._stop.set()
        self._queue.put(_STOP)
        if self._thread is not None:
            self._thread.join(timeout=max(0.0, timeout))
        with self._password_lock:
            self._passwords.clear()
        with self._source_path_lock:
            self._source_paths.clear()

    def _worker_main(self) -> None:
        while not self._stop.is_set():
            item = self._queue.get()
            try:
                if item is _STOP:
                    return
                assert isinstance(item, int)
                self.run_unit(item)
            except Exception:
                LOGGER.exception("Knowledge import worker could not finish attempt %s", item)
            finally:
                self._queue.task_done()

    def _process_import(self, import_id: int, dependency: JobDependency | None) -> JobDependency | None:
        if dependency is not None and self.ocr_preparation is not None:
            self._raise_if_cancelled(import_id)
            outcome = self.ocr_preparation.result(dependency, import_id)
            if isinstance(outcome, JobDependency):
                return outcome
            if outcome.status is not JobStatus.SUCCEEDED:
                self._take_password(import_id)
                code = outcome.error_summary or "knowledge_ocr_cancelled"
                self._record_failure(import_id, ValidationError("OCR unavailable.", error_code=code, retryable=True))
                return None
        password = self._take_password(import_id)
        prepared = self._prepare_source_snapshot(import_id)
        if prepared is None:
            return
        source_path, probe, identity_values = prepared
        self._raise_if_cancelled(import_id)
        generation_id = reserve_ids(self._session_factory)[0]
        identity = CanonicalIdentity(
            **identity_values,
            canonical_generation_id=generation_id,
            media_type=probe.media_type,
            title=Path(str(identity_values["display_name"])).stem,
        )
        request = KnowledgeImportWorkerRequest(
            paths=self._paths,
            import_id=import_id,
            source_path=str(source_path),
            expected_source_sha256=str(identity_values["source_sha256"]),
            expected_source_format=str(identity_values["source_format"]),
            expected_media_type=probe.media_type,
            identity=identity,
            password=password,
            automatic_ocr=self.ocr_preparation is not None,
        )
        scheduler = self._scheduler
        try:
            result = self._worker_runner.run(
                request,
                is_cancelled=lambda: self._stop.is_set()
                or (scheduler is not None and scheduler.stopping)
                or self._cancel_requested(import_id),
                on_event=lambda event: self._handle_worker_event(import_id, event),
            )
        except KnowledgeImportWorkerCancelled:
            if scheduler is not None and scheduler.stopping:
                raise JobInterrupted from None
            if self._stop.is_set() and not self._cancel_requested(import_id):
                self._advance(import_id, status="queued", phase="queued")
                self._log_event(
                    import_id,
                    phase="queued",
                    event_code="worker_interrupted_for_shutdown",
                    level="warning",
                )
                return
            self._mark_import_cancelled(import_id)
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
        if self.ocr_preparation is not None and (
            result.status == "ocr_required" or result.error_code == "knowledge_ocr_initialize_failed"
        ):
            self._raise_if_cancelled(import_id)
            if dependency is not None:
                raise ValidationError(
                    "OCR is still unavailable after preparation.",
                    error_code="knowledge_ocr_setup_failed", retryable=True,
                )
            pending = self.ocr_preparation.require(import_id)
            self._remember_password(import_id, password)
            self._advance(import_id, status="running", phase="waiting_for_ocr")
            return pending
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
            result.canonical_generation_id != generation_id
            or result.media_type != probe.media_type
            or result.envelope_sha256 is None
            or result.content_ir_sha256 is None
            or result.staged_relative_path is None
        ):
            raise ValidationError(
                SAFE_IMPORT_ERRORS["knowledge_canonical_integrity_failed"],
                error_code="knowledge_canonical_integrity_failed",
            )
        self._raise_if_cancelled(import_id)
        self._advance(import_id, status="running", phase="publishing_canonical")
        self._log_event(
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

        self._raise_if_cancelled(import_id)
        now = utc_now()
        try:
            with self._session_factory() as session:
                row = self._knowledge_repo.get_import(session, import_id)
                if row is None:
                    return
                if row.cancel_requested:
                    self._mark_cancelled(row, session)
                    return
                existing = self._knowledge_repo.get_document_by_source_sha256(
                    session,
                    library_id=row.library_id,
                    source_sha256=row.source_sha256,
                )
                if existing is not None:
                    row.planned_document_id = existing.id
                    row.attempt_number = self._next_attempt_number(
                        session,
                        planned_document_id=existing.id,
                        excluding_import_id=row.id,
                    )
                    row.status = "reused"
                    row.phase = "completed"
                    row.document_id = existing.id
                    row.canonical_generation_id = existing.canonical_generation_id
                    row.source_artifact_id = existing.source_artifact_id
                    row.reused_existing = True
                    row.updated_at = now
                    self._knowledge_repo.save_import(session, row)
                    session.commit()
                    self._log_event(
                        import_id,
                        phase="completed",
                        event_code="document_reused",
                    )
                    return
                document = KnowledgeDocumentRow(
                    id=identity_values["document_id"],
                    library_id=str(identity_values["library_id"]),
                    title=Path(str(identity_values["display_name"])).stem,
                    source_artifact_id=identity_values["source_artifact_id"],
                    source_sha256=str(identity_values["source_sha256"]),
                    source_format=str(identity_values["source_format"]),
                    canonical_path=None,
                    canonical_generation_id=generation_id,
                    retrieval_generation_id=None,
                    retrieval_status="pending",
                )
                document = self._knowledge_repo.create_document(session, document)
                generation = KnowledgeCanonicalGenerationRow(
                    id=generation_id,
                    document_id=document.id,
                    import_id=row.id,
                    source_artifact_id=document.source_artifact_id,
                    library_id=document.library_id,
                    source_sha256=str(identity_values["source_sha256"]),
                    source_format=str(identity_values["source_format"]),
                    media_type=probe.media_type,
                    display_name=str(identity_values["display_name"]),
                    envelope_sha256=stored.envelope_sha256,
                    content_ir_sha256=stored.content_ir_sha256,
                    relative_path=stored.relative_path,
                    schema_version=CANONICAL_SCHEMA_VERSION,
                    pipeline_payload=dict(result.pipeline),
                    warnings_payload=list(result.warnings),
                    compatibility_state="verified",
                )
                self._knowledge_repo.create_canonical_generation(session, generation)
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
                self._knowledge_repo.save_import(session, row)
                session.commit()
        except IntegrityError:
            self._converge_duplicate(import_id)
            return
        self._log_event(import_id, phase="completed", event_code="import_completed")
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

    def _prepare_source_snapshot(
        self,
        import_id: int,
    ) -> tuple[Path, FileProbeResult, dict[str, Any]] | None:
        return prepare_source_snapshot(
            import_id,
            session_factory=self._session_factory,
            knowledge_repo=self._knowledge_repo,
            artifacts=self._artifacts,
            store=self._store,
            probe=self._probe,
            take_source_path=self._take_source_path,
            advance=self._advance,
            log_event=self._log_event,
            raise_if_cancelled=self._raise_if_cancelled,
            next_attempt_number=self._next_attempt_number,
            corpus_changed_notifier=self._corpus_changed_notifier,
        )

    def _completed_result(self, import_id: int) -> KnowledgeImportResult | None:
        with self._session_factory() as session:
            row = self._knowledge_repo.get_import(session, import_id)
            if row is None:
                raise ValidationError("Knowledge import attempt was not found.")
            if row.status not in TERMINAL_IMPORT_STATUSES:
                return None
            if row.status in UNSUCCESSFUL_IMPORT_STATUSES:
                raise ValidationError(
                    row.error_summary or "Knowledge import could not be completed.",
                    error_code=row.error_code or "knowledge_import_failed",
                    retryable=row.retryable,
                )
            canonical_path: str | None = None
            if row.canonical_generation_id:
                generation = self._knowledge_repo.get_canonical_generation(session, row.canonical_generation_id)
                if generation is not None:
                    canonical_path = str(self._store.resolve_relative_path(generation.relative_path))
            if canonical_path is None and row.canonical_path:
                try:
                    canonical_path = str(
                        self._store.resolve_legacy_canonical_path(row.canonical_path)
                    )
                except ValidationError:
                    canonical_path = None
            document_id = row.document_id or row.planned_document_id
            if document_id is None:
                raise ValidationError("Completed knowledge import has no document reference.")
            return KnowledgeImportResult(
                import_id=row.id,
                document_id=document_id,
                source_artifact_id=row.source_artifact_id,
                source_sha256=row.source_sha256 or "",
                canonical_path=canonical_path,
                canonical_generation_id=row.canonical_generation_id,
                status=ImportCompletion(row.status),
                reused_existing=row.reused_existing,
            )

    def _submit(self, import_id: int) -> None:
        if self._scheduler is not None:
            self._scheduler.enqueue(JobDomain.KNOWLEDGE, "import", import_id)
        elif not self._stop.is_set():
            self._queue.put(import_id)

    def run_import(self, import_id: int, dependency: JobDependency | None = None) -> JobDependency | None:
        try:
            return self._process_import(import_id, dependency)
        except JobInterrupted:
            raise
        except ImportCancelled:
            return None
        except Exception as exc:
            LOGGER.exception(
                "Knowledge import attempt failed",
                extra={"event_name": "knowledge.import.failed", "import_id": import_id},
            )
            self._record_failure(import_id, exc)
            return None
        finally:
            self._store.discard_staged_canonical_bundle(import_id)

    def run_unit(self, import_id: int) -> JobDependency | None:
        return self.run_import(import_id)

    def job_outcome(self, import_id: int) -> tuple[str, str | None]:
        with self._session_factory() as session:
            row = self._knowledge_repo.get_import(session, import_id)
            if row is None:
                return ("failed", "Knowledge import is missing.")
            return (row.status, row.error_summary)

    def cancel_unit(self, import_id: int) -> None:
        self._cancel_import(import_id)

    def recover_pending(self) -> list[int]:
        """仅恢复排队或执行中的导入，包括等待 OCR 的导入。源快照失效则要求重选，终态须显式重试。"""
        pending: list[int] = []
        with self._session_factory() as session:
            rows = self._knowledge_repo.list_imports_by_status(
                session, statuses=["queued", "running"],
            )
            for row in rows:
                artifact = session.get(ArtifactRow, row.source_artifact_id) if row.source_artifact_id else None
                try:
                    if artifact is None or not row.source_sha256:
                        raise ValidationError("Knowledge source snapshot is unavailable.")
                    self._store.verify_source_snapshot(
                        Path(artifact.absolute_path),
                        expected_sha256=row.source_sha256,
                    )
                except ValidationError:
                    row.status = "needs_attention"
                    row.phase = "source_reselection_required"
                    row.error_code = "knowledge_source_reselection_required"
                    row.error_summary = SAFE_IMPORT_ERRORS[
                        "knowledge_source_reselection_required"
                    ]
                    row.retryable = True
                else:
                    row.status = "queued"
                    row.phase = "queued"
                    row.error_code = None
                    row.error_summary = None
                    pending.append(row.id)
                row.updated_at = utc_now()
                self._knowledge_repo.save_import(session, row)
            session.commit()
        return pending

    def cleanup_storage_orphans(self) -> None:
        """Reclaim only source/canonical objects with no live SQLite authority."""

        root = knowledge_root(self._paths)
        canonical_paths: list[str] = []
        source_paths: list[str] = []
        with self._session_factory() as session:
            imports = self._knowledge_repo.list_all_imports(session)
            documents = self._knowledge_repo.list_all_documents(session)
            generations = self._knowledge_repo.list_all_canonical_generations(session)
            registered_artifacts = list(session.exec(select(ArtifactRow)))
            source_artifact_ids = {
                artifact_id
                for artifact_id in (
                    *(row.source_artifact_id for row in imports),
                    *(row.source_artifact_id for row in documents),
                    *(row.source_artifact_id for row in generations),
                )
                if artifact_id
            }
            for artifact_id in source_artifact_ids:
                artifact = session.get(ArtifactRow, artifact_id)
                if artifact is not None and is_current_source_cas_reference(
                    Path(artifact.absolute_path), root
                ):
                    source_paths.append(artifact.absolute_path)
            for artifact in registered_artifacts:
                if is_current_source_cas_reference(
                    Path(artifact.absolute_path), root
                ):
                    source_paths.append(artifact.absolute_path)
            canonical_paths.extend(row.relative_path for row in generations)
        try:
            result = KnowledgeImportStorageMaintenance(root).cleanup(
                referenced_source_paths=source_paths,
                referenced_canonical_paths=canonical_paths,
            )
        except KnowledgeImportStorageMaintenanceError:
            LOGGER.warning(
                "Knowledge Import storage maintenance skipped an unsafe topology",
                extra={"event_name": "knowledge.import.storage_maintenance_skipped"},
            )
            return
        reclaimed = (
            result.source_cas_quarantined
            + result.canonical_bundles_quarantined
            + result.source_staging_quarantined
            + result.canonical_staging_quarantined
        )
        if reclaimed or result.trash_remaining:
            LOGGER.info(
                "Knowledge Import storage maintenance completed",
                extra={
                    "event_name": "knowledge.import.storage_maintenance_completed",
                    "reclaimed_count": reclaimed,
                    "trash_remaining": result.trash_remaining,
                },
            )

    def _advance(self, import_id: int, *, status: str, phase: str) -> bool:
        with self._session_factory() as session:
            row = self._knowledge_repo.get_import(session, import_id)
            if row is None or row.status in TERMINAL_IMPORT_STATUSES:
                return False
            row.status = status
            row.phase = phase
            row.updated_at = utc_now()
            self._knowledge_repo.save_import(session, row)
            session.commit()
            return True

    def _handle_worker_event(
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
            self._advance(import_id, status="running", phase=event.phase)
        self._log_event(
            import_id,
            phase=event.phase,
            event_code=event.event_code,
            level=event.level,
        )

    def _log_event(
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

    def _cancel_requested(self, import_id: int) -> bool:
        with self._session_factory() as session:
            row = self._knowledge_repo.get_import(session, import_id)
            return bool(
                row is None
                or row.cancel_requested
                or row.status == "cancelled"
            )

    def _mark_import_cancelled(self, import_id: int) -> None:
        with self._session_factory() as session:
            row = self._knowledge_repo.get_import(session, import_id)
            if row is None or row.status in ImportCompletion:
                return
            self._mark_cancelled(row, session)
        self._log_event(
            import_id,
            phase="cancelled",
            event_code="import_cancelled",
            level="warning",
        )

    def _raise_if_cancelled(self, import_id: int) -> None:
        with self._session_factory() as session:
            row = self._knowledge_repo.get_import(session, import_id)
            if row is not None and row.cancel_requested:
                self._mark_cancelled(row, session)
                raise ImportCancelled

    def _mark_cancelled(self, row: KnowledgeImportRow, session) -> None:
        self._take_password(row.id)
        row.status = "cancelled"
        row.phase = "cancelled"
        row.error_code = "knowledge_import_cancelled"
        row.error_summary = SAFE_IMPORT_ERRORS["knowledge_import_cancelled"]
        row.retryable = True
        row.updated_at = utc_now()
        self._knowledge_repo.save_import(session, row)
        session.commit()

    def _record_failure(self, import_id: int, exc: Exception) -> None:
        code = getattr(exc, "error_code", None)
        if not isinstance(code, str) or not code:
            code = "knowledge_import_failed"
        needs_attention = code in {
            "knowledge_password_required",
            "knowledge_password_invalid",
            "knowledge_source_reselection_required",
        }
        with self._session_factory() as session:
            row = self._knowledge_repo.get_import(session, import_id)
            if row is None or row.status in TERMINAL_IMPORT_STATUSES:
                return
            row.status = "needs_attention" if needs_attention else "failed"
            row.phase = "needs_attention" if needs_attention else "failed"
            row.error_code = code
            row.error_summary = SAFE_IMPORT_ERRORS.get(code, SAFE_IMPORT_ERRORS["knowledge_import_failed"])
            row.retryable = bool(getattr(exc, "retryable", False) or needs_attention)
            row.updated_at = utc_now()
            self._knowledge_repo.save_import(session, row)
            session.commit()
        self._log_event(
            import_id,
            phase="needs_attention" if needs_attention else "failed",
            event_code=code,
            level="warning" if needs_attention else "error",
        )

    def _converge_duplicate(self, import_id: int) -> None:
        with self._session_factory() as session:
            row = self._knowledge_repo.get_import(session, import_id)
            if row is None or not row.source_sha256:
                return
            existing = self._knowledge_repo.get_document_by_source_sha256(
                session,
                library_id=row.library_id,
                source_sha256=row.source_sha256,
            )
            if existing is None:
                raise ValidationError("Concurrent Knowledge publication did not converge.")
            row.planned_document_id = existing.id
            row.attempt_number = self._next_attempt_number(
                session,
                planned_document_id=existing.id,
                excluding_import_id=row.id,
            )
            row.status = "reused"
            row.phase = "completed"
            row.document_id = existing.id
            row.canonical_generation_id = existing.canonical_generation_id
            row.source_artifact_id = existing.source_artifact_id
            row.reused_existing = True
            row.updated_at = utc_now()
            self._knowledge_repo.save_import(session, row)
            session.commit()
        self._log_event(
            import_id,
            phase="completed",
            event_code="document_reused",
        )

    def _next_attempt_number(
        self,
        session,
        *,
        planned_document_id: int,
        excluding_import_id: int | None = None,
    ) -> int:
        return self._knowledge_repo.max_attempt_number(
            session,
            planned_document_id=planned_document_id,
            excluding_import_id=excluding_import_id,
        ) + 1

    def _remember_password(self, import_id: int, password: str | None) -> None:
        if password:
            with self._password_lock:
                self._passwords[import_id] = password

    def _take_password(self, import_id: int) -> str | None:
        with self._password_lock:
            return self._passwords.pop(import_id, None)

    def _remember_source_path(self, import_id: int, source_path: Path) -> None:
        with self._source_path_lock:
            self._source_paths[import_id] = source_path

    def _take_source_path(self, import_id: int) -> Path | None:
        with self._source_path_lock:
            return self._source_paths.pop(import_id, None)
