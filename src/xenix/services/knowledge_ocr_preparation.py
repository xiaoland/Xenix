"""One consumer-only, replayable preparation of the current local OCR catalog."""

from __future__ import annotations

from collections.abc import Callable
import threading

from sqlalchemy.orm import sessionmaker
from sqlmodel import Session, col, select

from ..exceptions import ValidationError
from .job_scheduler import JobCapabilities, JobDependency, JobInterrupted, JobOutcome, JobScheduler
from .paddle_ocr import PaddleOcrDeploymentService, PaddleOcrState
from .storage.identity import allocate_ids, reserve_ids
from .storage.models import JobDomain, JobRow, JobStatus, KnowledgeImportRow, utc_now


OCR_ERRORS = {
    "knowledge_ocr_catalog_unavailable": "This build has no OCR component. Update Xenix and retry.",
    "knowledge_ocr_download_failed": "Could not download OCR. Check your connection and retry.",
    "knowledge_ocr_bundle_integrity_failed": "OCR verification failed. Retry to get a verified copy.",
    "knowledge_ocr_self_test_failed": "The OCR self-test failed. Retry or update Xenix.",
    "knowledge_ocr_cancelled": "OCR preparation was cancelled. Retry to continue importing.",
    "knowledge_ocr_setup_failed": "Could not prepare OCR. Check free disk space and retry.",
}


def _preparation_failure(code: str | None) -> JobOutcome:
    """Translate deployment diagnostics into the same retry categories used by waiting imports."""
    if code == "knowledge_ocr_cancelled":
        return JobOutcome(JobStatus.CANCELLED, code)
    if code in {"knowledge_ocr_bundle_source_unavailable", "knowledge_ocr_download_unavailable"}:
        code = "knowledge_ocr_catalog_unavailable"
    elif code in {"knowledge_ocr_bundle_invalid", "knowledge_ocr_bundle_source_mismatch"}:
        code = "knowledge_ocr_bundle_integrity_failed"
    if code not in OCR_ERRORS:
        code = "knowledge_ocr_setup_failed"
    return JobOutcome(JobStatus.FAILED, code)


class KnowledgeOcrPreparation:
    """所有导入共享一项准备任务。等待会释放执行槽，取消单个导入不影响其他等待者。

    调度器在准备结束时唤醒仍在等待的导入。准备成功后重跑解析一次，失败或取消则保留源文件，
    由用户重试。只有启动复验失败且已有导入在等时才自动转为修复。
    """

    domain = JobDomain.KNOWLEDGE
    kind = "ocr_preparation"
    concurrency_limit = 1

    def __init__(
        self,
        scheduler: JobScheduler,
        session_factory: sessionmaker[Session],
        deployment: PaddleOcrDeploymentService,
        retry_import: Callable[[int], object],
    ) -> None:
        self._scheduler = scheduler
        self._sessions = session_factory
        self._deployment = deployment
        self._retry_import = retry_import
        self._cancelled: set[int] = set()
        self._lock = threading.Lock()
        self._admission = threading.Lock()

    def require(self, import_id: int | None = None) -> JobDependency:
        """加入活动任务，或为新导入创建任务。结束前已受理的导入共享该次准备结果，包括快速失败。"""
        with self._admission, self._sessions() as session:
            if self._scheduler.stopping:
                raise JobInterrupted
            latest = session.exec(
                select(JobRow).where(JobRow.domain == self.domain, JobRow.kind == self.kind)
                .order_by(col(JobRow.id).desc()).limit(1)
            ).first()
            if latest is not None:
                if latest.status in {JobStatus.QUEUED, JobStatus.RUNNING}:
                    return JobDependency(latest.reference)
                if import_id is not None and latest.phase != "refreshing_verification":
                    source = session.get(KnowledgeImportRow, import_id)
                    if source and latest.finished_at and source.created_at <= latest.finished_at:
                        return JobDependency(latest.reference)
            reference = reserve_ids(self._sessions)[0]
            self._scheduler.enqueue(self.domain, self.kind, reference)
            return JobDependency(reference)

    def result(self, dependency: JobDependency, import_id: int) -> JobOutcome | JobDependency:
        """返回尚需等待的依赖或本次最终结果。启动复验失败时，等待者改为共享一次按需准备。"""
        with self._sessions() as session:
            job = session.exec(select(JobRow).where(
                JobRow.domain == self.domain, JobRow.kind == self.kind, JobRow.reference == dependency.reference,
            )).one()
            if job.status in {JobStatus.QUEUED, JobStatus.RUNNING}:
                return dependency
            if job.phase == "refreshing_verification" and job.status is JobStatus.FAILED:
                # A scan arrived during the local startup check. Now there is
                # an actual need for a repair, which can require a download.
                return self.require(import_id)
            return JobOutcome(job.status, job.error_summary)

    def recover(self, session: Session, jobs: list[JobRow]) -> list[int]:
        """重启后以原编号重排未完成任务。没有在途任务时只复验现有组件，不主动下载。"""
        if not jobs and self._deployment.status_snapshot().state is PaddleOcrState.CHECKING:
            # Only an existing generation with stale/missing verification
            # needs startup work. Never fetch a component on startup alone.
            reference = allocate_ids(session.connection())[0]
            session.add(JobRow(
                domain=self.domain, kind=self.kind, reference=reference,
                status=JobStatus.QUEUED, phase="refreshing_verification",
            ))
            return [reference]
        for job in jobs:
            job.status = JobStatus.QUEUED
            if job.phase != "refreshing_verification":
                job.phase = "queued"
            job.started_at = None
            job.updated_at = utc_now()
        return [job.reference for job in jobs]

    def run(self, job: JobRow) -> JobOutcome:
        def checkpoint() -> None:
            with self._lock:
                if job.reference in self._cancelled or self._scheduler.stopping:
                    raise ValidationError("OCR preparation interrupted.", error_code="knowledge_ocr_cancelled")

        def report(phase: str) -> None:
            if phase != "ready":
                checkpoint()
            self._scheduler.report_phase(self.domain, job.reference, phase)

        with self._scheduler.external_io(self.domain):
            try:
                if job.phase == "refreshing_verification":
                    return self._verify_active(checkpoint, report)
                self._deployment.prepare_for_import(progress=report, checkpoint=checkpoint)
                return JobOutcome(JobStatus.SUCCEEDED)
            except ValidationError as exc:
                with self._lock:
                    cancelled = job.reference in self._cancelled
                if self._scheduler.stopping and not cancelled:
                    raise JobInterrupted from None
                return _preparation_failure(exc.error_code)
            finally:
                with self._lock:
                    self._cancelled.discard(job.reference)

    def _verify_active(self, checkpoint: Callable[[], None], report: Callable[[str], None]) -> JobOutcome:
        """Startup may verify the installed generation offline. Only a waiting import can schedule a repair."""
        checkpoint()
        if self._deployment.verify_active(checkpoint=checkpoint).state is not PaddleOcrState.READY:
            return JobOutcome(JobStatus.FAILED, "knowledge_ocr_bundle_integrity_failed")
        report("ready")
        return JobOutcome(JobStatus.SUCCEEDED)

    def request_cancel(self, job: JobRow) -> None:
        if job.status is JobStatus.RUNNING:
            with self._lock:
                self._cancelled.add(job.reference)

    def retryable_imports(self, dependency: JobDependency, *, import_id: int | None = None) -> list[int]:
        """批量重试只选本次准备导致失败且尚无后继的可重试导入。指定单项时也允许重试主动取消的导入。"""
        statement = (
            select(KnowledgeImportRow.id)
            .join(JobRow, col(JobRow.reference) == col(KnowledgeImportRow.id))
            .where(
                JobRow.domain == self.domain, JobRow.kind == "import", JobRow.phase == dependency.phase,
                col(KnowledgeImportRow.error_code).in_(
                    [*OCR_ERRORS, "knowledge_import_cancelled"] if import_id is not None else OCR_ERRORS
                ),
                col(KnowledgeImportRow.retryable).is_(True),
                col(KnowledgeImportRow.id).not_in(
                    select(KnowledgeImportRow.retry_of).where(col(KnowledgeImportRow.retry_of).is_not(None))
                ),
            )
            .order_by(col(KnowledgeImportRow.id))
        )
        if import_id is not None:
            statement = statement.where(KnowledgeImportRow.id == import_id)
        with self._sessions() as session:
            return list(session.exec(statement))

    def capabilities(self, job: JobRow) -> JobCapabilities:
        if job.status in {JobStatus.FAILED, JobStatus.CANCELLED}:
            dependency = JobDependency(job.reference)
            if self.retryable_imports(dependency):
                return JobCapabilities(can_retry=True)
            # A local startup check can fail without a pending import. Only
            # the latest standalone attempt can ask for an explicit repair.
            with self._sessions() as session:
                linked = select(JobRow.id).where(JobRow.domain == self.domain, JobRow.phase == dependency.phase)
                newer = select(JobRow.id).where(
                    JobRow.domain == self.domain, JobRow.kind == self.kind, JobRow.id > job.id,
                )
                standalone = not session.exec(select(linked.exists() | newer.exists())).one()
            return JobCapabilities(can_retry=standalone)
        return JobCapabilities(
            can_cancel=job.status in {JobStatus.QUEUED, JobStatus.RUNNING}
            and job.phase not in {"activating_bundle", "ready"},
        )

    def retry(self, job: JobRow) -> None:
        imports = self.retryable_imports(JobDependency(job.reference))
        if not imports:
            self.require()
        for import_id in imports:
            self._retry_import(import_id)
