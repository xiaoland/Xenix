from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import sessionmaker
from sqlmodel import Session, col, select

from .audit_contracts import CatalogScope, JobScope, ThreadScope
from .job_scheduler import JobActions, JobCapabilities
from .job_status import knowledge_job_status, ml_job_status
from .knowledge_ocr_preparation import OCR_ERRORS, KnowledgeOcrPreparation
from .knowledge_task_query import KnowledgeTaskQueryService
from .storage.models import ConversationThreadRow, DatasetRow, JobDomain, JobRow, JobStatus, MLTaskRow


@dataclass(frozen=True)
class JobItem:
    """Stable presentation projection over a domain-owned unit of work."""

    reference: str
    raw_reference: int
    domain: JobDomain
    kind: str
    target: str
    status: JobStatus
    phase: str
    updated_at: datetime
    error_summary: str | None = None
    thread_id: int | None = None
    thread_title: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error_code: str | None = None

    def available_actions(self, scheduler: JobActions) -> JobCapabilities:
        """只展示调度器和当前列表快照均允许的操作，防止已更新的操作出现在旧详情上。"""
        return scheduler.capabilities(self.domain, self.raw_reference).for_status(self.status)

    @property
    def active(self) -> bool:
        return self.status in {JobStatus.QUEUED, JobStatus.RUNNING}


class JobQueryService:
    """Read-only, cross-domain job feed.

    Lifecycle authority deliberately remains with the originating Knowledge or ML
    service. This service provides one vocabulary for consumers such as the GUI.
    """

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        knowledge_tasks: KnowledgeTaskQueryService | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._knowledge_tasks = knowledge_tasks or KnowledgeTaskQueryService(session_factory)

    def list_jobs(
        self,
        *,
        domain: JobDomain | str | None = None,
        status: JobStatus | str | None = None,
        search: str = "",
        limit: int = 200,
        scope: JobScope = CatalogScope.ALL,
    ) -> list[JobItem]:
        """默认返回全局任务，含知识库和无来源记录。引用其他会话的成果不会转移发起任务。"""
        if scope is CatalogScope.EMPTY:
            return []
        bounded_limit = max(1, int(limit))
        thread_id = scope.thread_id if isinstance(scope, ThreadScope) else None
        jobs: list[JobItem] = []
        if thread_id is None and domain in {None, JobDomain.KNOWLEDGE}:
            jobs.extend(self._knowledge_jobs())
        if domain in {None, JobDomain.ML}:
            jobs.extend(self._ml_jobs(thread_id))

        normalized_search = search.strip().casefold()
        if status is not None:
            jobs = [job for job in jobs if job.status == status]
        if normalized_search:
            jobs = [
                job
                for job in jobs
                if normalized_search
                in " ".join((job.reference, job.domain.value, job.kind, job.target, job.phase)).casefold()
            ]
        jobs.sort(key=lambda job: (job.updated_at, job.reference), reverse=True)
        return jobs[:bounded_limit]

    def _knowledge_jobs(self) -> list[JobItem]:
        items = [
            JobItem(
                reference=f"knowledge:{task.reference}",
                raw_reference=task.job_reference,
                domain=JobDomain.KNOWLEDGE,
                kind=task.kind,
                target=task.target,
                status=knowledge_job_status(task.status),
                phase=task.phase,
                updated_at=task.updated_at,
                error_summary=task.error_summary or task.error_code,
                error_code=task.error_code,
            )
            for task in self._knowledge_tasks.list_tasks(limit=None)
        ]
        with self._session_factory() as session:
            preparations = session.exec(select(JobRow).where(
                JobRow.domain == JobDomain.KNOWLEDGE, JobRow.kind == KnowledgeOcrPreparation.kind,
            ))
            for job in preparations:
                items.append(JobItem(
                    reference=f"knowledge:ocr:{job.reference}",
                    raw_reference=job.reference,
                    domain=job.domain,
                    kind=job.kind,
                    target="OCR",
                    status=job.status,
                    phase=job.phase,
                    updated_at=job.updated_at,
                    error_summary=OCR_ERRORS.get(job.error_summary or ""),
                    error_code=job.error_summary,
                    started_at=job.started_at,
                    finished_at=job.finished_at,
                ))
        return items

    def _ml_jobs(self, thread_id: int | None) -> list[JobItem]:
        statement = (
            select(MLTaskRow, col(ConversationThreadRow.id), col(ConversationThreadRow.title), col(DatasetRow.name))
            .select_from(MLTaskRow)
            .outerjoin(ConversationThreadRow, col(ConversationThreadRow.id) == col(MLTaskRow.origin_thread_id))
            .outerjoin(DatasetRow, col(DatasetRow.id) == col(MLTaskRow.dataset_id))
        )
        if thread_id is not None:
            statement = statement.where(MLTaskRow.origin_thread_id == thread_id)
        with self._session_factory() as session:
            rows = session.exec(statement).all()

        return [
            JobItem(
                reference=f"ml:{task.id}",
                raw_reference=task.id,
                domain=JobDomain.ML,
                kind=task.task_type.value,
                target=(
                    dataset_name if dataset_name is not None
                    else str(task.dataset_id if task.dataset_id is not None else task.project_id)
                ),
                status=ml_job_status(task.status.value),
                phase=task.status.value,
                updated_at=task.updated_at,
                error_summary=task.error_summary,
                thread_id=task.origin_thread_id,
                thread_title=(title or f"#{owner_id}") if owner_id is not None else None,
                started_at=task.started_at,
                finished_at=task.finished_at,
            )
            for task, owner_id, title, dataset_name in rows
        ]


__all__ = ["JobDomain", "JobItem", "JobQueryService", "JobStatus"]
