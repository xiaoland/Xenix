from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy.orm import sessionmaker
from sqlmodel import Session, col, select

from ...config import AppPaths
from ...exceptions import ValidationError
from ..artifact_service import ArtifactService
from ..job_scheduler import JobDependency, JobInterrupted
from ..knowledge_content_store import (
    KnowledgeContentStore,
)
from ..knowledge_formats import SUPPORTED_KNOWLEDGE_SUFFIXES
from ..knowledge_import_contracts import (
    TERMINAL_IMPORT_STATUSES,
    UNSUCCESSFUL_IMPORT_STATUSES,
    ImportCompletion,
    KnowledgeImportReceipt,
    KnowledgeImportResult,
    KnowledgeImportView,
)
from ..knowledge_import_storage_maintenance import (
    KnowledgeImportStorageMaintenance,
    KnowledgeImportStorageMaintenanceError,
)
from ..knowledge_import_worker import (
    KnowledgeImportWorkerRunner,
    LocalKnowledgeImportWorkerRunner,
)
from ..knowledge_ocr_preparation import KnowledgeOcrPreparation
from ..knowledge_pipeline import MAX_SOURCE_BYTES, FileProbe
from ..knowledge_task_logs import KnowledgeTaskLogEntry, KnowledgeTaskLogStore
from ..storage.identity import reserve_ids
from ..storage.layout import knowledge_root
from ..storage.models import (
    ArtifactRow,
    JobDomain,
    KnowledgeImportRow,
    utc_now,
)
from ..storage.repositories import KnowledgeRepository
from .attempts import ImportAttempts
from .errors import SAFE_IMPORT_ERRORS, ImportCancelled
from .pipeline import CanonicalPublisher, ImportPipeline
from .snapshot import SourceSnapshots, is_current_source_cas_reference

if TYPE_CHECKING:
    from ..job_scheduler import JobScheduler
    from ..paddle_ocr import PaddleOcrDeploymentService

_STOP = object()
LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class ImportExecution:
    """Use the shared scheduler when present, otherwise a local queue or manual dispatch."""

    scheduler: JobScheduler | None = None
    automatic_ocr: PaddleOcrDeploymentService | None = None
    worker_runner: KnowledgeImportWorkerRunner | None = None
    start_worker: bool = True


_DEFAULT_EXECUTION = ImportExecution()


def _source_format(path: Path) -> str:
    suffix = path.suffix.casefold()
    return "jpeg" if suffix in {".jpg", ".jpeg"} else suffix.lstrip(".")


class KnowledgeImportService:
    """Own durable import admission, serialized execution, recovery, and shutdown."""

    def __init__(
        self,
        *,
        paths: AppPaths,
        session_factory: sessionmaker[Session],
        artifact_service: ArtifactService,
        knowledge_repository: KnowledgeRepository,
        execution: ImportExecution = _DEFAULT_EXECUTION,
        canonical_ready_notifier: Callable[[int, int, int | None], object] | None = None,
        corpus_changed_notifier: Callable[[str], object] | None = None,
    ) -> None:
        self._paths = paths
        self._session_factory = session_factory
        self._knowledge_repo = knowledge_repository
        self._store = KnowledgeContentStore(paths)
        self._task_logs = KnowledgeTaskLogStore(paths)
        self._probe = FileProbe()
        self._attempts = ImportAttempts(session_factory, knowledge_repository, self._task_logs)
        scheduler = execution.scheduler
        automatic_ocr = execution.automatic_ocr
        self._scheduler = scheduler
        self.ocr_preparation: KnowledgeOcrPreparation | None = None
        if automatic_ocr is not None:
            if scheduler is None:
                raise ValueError("Automatic OCR requires the job scheduler.")
            self.ocr_preparation = KnowledgeOcrPreparation(
                scheduler,
                session_factory,
                automatic_ocr,
                self.retry_import,
            )
            scheduler.register_handler(self.ocr_preparation)
        self._queue: queue.Queue[int | object] = queue.Queue()
        self._mutation_lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._pipeline = ImportPipeline(
            paths,
            self._attempts,
            SourceSnapshots(self._attempts, artifact_service, self._store, self._probe, corpus_changed_notifier),
            CanonicalPublisher(self._attempts, self._store, canonical_ready_notifier),
            execution.worker_runner or LocalKnowledgeImportWorkerRunner(),
            self._stop,
            scheduler,
            self.ocr_preparation,
        )
        self.cleanup_storage_orphans()
        if scheduler is None:
            pending = self.recover_pending()
            if execution.start_worker:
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
                source_format=_source_format(source),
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
        self._attempts.remember_source_path(import_id, source)
        self._attempts.remember_password(import_id, password)
        self._attempts.log_event(import_id, phase="queued", event_code="import_queued")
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
                session,
                retry_of_id=previous.id,
            )
            if existing_retry is not None:
                return KnowledgeImportReceipt(
                    existing_retry.id,
                    existing_retry.status,
                    existing_retry.reused_existing,
                )

            source_reference = self._retry_source(session, previous, source_path)
            reuse_snapshot = source_reference is None
            latest_attempt = session.exec(
                select(KnowledgeImportRow.attempt_number)
                .where(KnowledgeImportRow.planned_document_id == previous.planned_document_id)
                .order_by(col(KnowledgeImportRow.attempt_number).desc())
            ).first()
            row = KnowledgeImportRow(
                library_id=previous.library_id,
                original_file_name=(
                    source_reference.name if source_reference is not None else previous.original_file_name
                ),
                source_format=previous.source_format if source_reference is None else _source_format(source_reference),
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
            self._attempts.remember_source_path(row.id, source_reference)
        self._attempts.remember_password(row.id, password)
        self._attempts.log_event(row.id, phase="queued", event_code="import_retry_queued")
        self._submit(row.id)
        return KnowledgeImportReceipt(row.id, row.status, False)

    def _retry_source(self, session: Session, previous: KnowledgeImportRow, source_path: Path | None) -> Path | None:
        """A verified durable snapshot takes precedence over a new file selection."""
        artifact = session.get(ArtifactRow, previous.source_artifact_id) if previous.source_artifact_id else None
        if artifact is not None and previous.source_sha256:
            try:
                self._store.verify_source_snapshot(
                    Path(artifact.absolute_path),
                    expected_sha256=previous.source_sha256,
                )
            except ValidationError:
                pass
            else:
                return None
        if source_path is None:
            raise ValidationError(
                "Select the source file again to retry this import.",
                error_code="knowledge_source_reselection_required",
                retryable=True,
            )
        source_reference = source_path.expanduser().resolve()
        if not source_reference.is_file() or source_reference.suffix.casefold() not in SUPPORTED_KNOWLEDGE_SUFFIXES:
            raise ValidationError(
                "The selected Knowledge source cannot be used for retry.",
                error_code="knowledge_source_reselection_required",
                retryable=True,
            )
        return source_reference

    def cancel_import(self, import_id: int) -> bool:
        if self._scheduler is not None:
            return self._scheduler.request_cancel(JobDomain.KNOWLEDGE, import_id)
        return self._attempts.cancel_import(import_id)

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
        self._attempts.clear_secrets()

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
                    canonical_path = str(self._store.resolve_legacy_canonical_path(row.canonical_path))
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
            return self._pipeline.process(import_id, dependency)
        except JobInterrupted:
            raise
        except ImportCancelled:
            return None
        except Exception as exc:
            LOGGER.exception(
                "Knowledge import attempt failed",
                extra={"event_name": "knowledge.import.failed", "import_id": import_id},
            )
            self._attempts.record_failure(import_id, exc)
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
        self._attempts.cancel_import(import_id)

    def recover_pending(self) -> list[int]:
        """仅恢复排队或执行中的导入，包括等待 OCR 的导入。源快照失效则要求重选，终态须显式重试。"""
        pending: list[int] = []
        with self._session_factory() as session:
            rows = self._knowledge_repo.list_imports_by_status(
                session,
                statuses=["queued", "running"],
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
                    row.error_summary = SAFE_IMPORT_ERRORS["knowledge_source_reselection_required"]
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
                if artifact is not None and is_current_source_cas_reference(Path(artifact.absolute_path), root):
                    source_paths.append(artifact.absolute_path)
            for artifact in registered_artifacts:
                if is_current_source_cas_reference(Path(artifact.absolute_path), root):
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
