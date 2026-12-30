from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from typing import Protocol
from unittest.mock import Mock

import pytest
from sqlmodel import Session, select

from xenix.services.job_scheduler import JobCapabilities, JobInterrupted, JobOutcome, JobScheduler
from xenix.services.knowledge_index_service import KnowledgeIndexKind, KnowledgeIndexService
from xenix.services.knowledge_job_handlers import KnowledgeIndexHandler
from xenix.services.storage.bootstrap import StorageContext
from xenix.services.storage.models import JobDomain, JobRow, JobStatus, utc_now


class FakeHandler:
    def __init__(self, domain: JobDomain = JobDomain.ML, *, kind: str | None = None, replay: bool = False) -> None:
        self.domain = domain
        self.kind = kind
        self.replay = replay
        self.runs: list[int] = []
        self.cancels: list[int] = []
        self.recovered_jobs: list[int] = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.release.set()
        self.error: Exception | None = None

    @property
    def concurrency_limit(self) -> int:
        return 1

    def recover(self, session: Session, jobs: list[JobRow]) -> list[int]:
        self.recovered_jobs = [job.reference for job in jobs]
        if not self.replay:
            return []
        for job in jobs:
            job.status = JobStatus.QUEUED
            session.add(job)
        return list(self.recovered_jobs)

    def run(self, job: JobRow) -> JobOutcome:
        self.runs.append(job.reference)
        self.entered.set()
        assert self.release.wait(5), "Test did not release the admitted worker"
        if self.error:
            raise self.error
        return JobOutcome(JobStatus.CANCELLED if job.reference in self.cancels else JobStatus.SUCCEEDED)

    def request_cancel(self, job: JobRow) -> None:
        self.cancels.append(job.reference)
        self.release.set()

    def capabilities(self, job: JobRow) -> JobCapabilities:
        return JobCapabilities(can_cancel=True)


class SchedulerFactory(Protocol):
    def __call__(self, *handlers: FakeHandler) -> JobScheduler: ...


@pytest.fixture
def scheduler_factory(storage: StorageContext) -> Iterator[SchedulerFactory]:
    schedulers: list[tuple[JobScheduler, tuple[FakeHandler, ...]]] = []

    def create(*handlers: FakeHandler) -> JobScheduler:
        scheduler = JobScheduler(storage.session_factory, handlers)
        schedulers.append((scheduler, handlers))
        return scheduler

    yield create
    for scheduler, handlers in reversed(schedulers):
        for handler in handlers:
            handler.release.set()
        scheduler.shutdown()


def _job(storage: StorageContext, domain: JobDomain, reference: int) -> JobRow:
    with storage.session_factory() as session:
        return session.exec(select(JobRow).where(JobRow.domain == domain, JobRow.reference == reference)).one()


def test_fifo_and_concurrency_share_one_budget_across_kinds(
    storage: StorageContext, scheduler_factory: SchedulerFactory,
) -> None:
    first = FakeHandler(JobDomain.KNOWLEDGE, kind="import")
    second = FakeHandler(JobDomain.KNOWLEDGE, kind="index_build")
    first.release.clear()
    scheduler = scheduler_factory(first, second)
    scheduler.enqueue(JobDomain.KNOWLEDGE, "index_build", 2)
    scheduler.enqueue(JobDomain.KNOWLEDGE, "import", 1)
    # Establish FIFO independently of wall-clock speed and randomly generated IDs.
    with storage.session_factory() as session:
        job = session.exec(select(JobRow).where(JobRow.reference == 1)).one()
        job.created_at = utc_now() - timedelta(days=1)
        session.add(job)
        session.commit()
    scheduler.start()
    assert first.entered.wait(5)
    assert _job(storage, JobDomain.KNOWLEDGE, 2).status is JobStatus.QUEUED
    assert not second.entered.is_set()
    first.release.set()
    assert scheduler.wait_idle(5)
    assert first.runs == [1]
    assert second.runs == [2]
    assert _job(storage, JobDomain.KNOWLEDGE, 2).status is JobStatus.SUCCEEDED


def test_unreadable_ml_capacity_allows_knowledge_dispatch_and_retries_ml(
    storage: StorageContext, scheduler_factory: SchedulerFactory,
) -> None:
    capacity_failed = threading.Event()
    capacity_restored = threading.Event()

    class MLHandler(FakeHandler):
        @property
        def concurrency_limit(self) -> int:
            if capacity_restored.is_set():
                return 1
            capacity_failed.set()
            raise ValueError("Unreadable ML worker settings")

    ml = MLHandler()
    knowledge = FakeHandler(JobDomain.KNOWLEDGE)
    scheduler = scheduler_factory(ml, knowledge)
    scheduler.enqueue(JobDomain.ML, "fit", 1)
    scheduler.start()
    assert capacity_failed.wait(5)
    scheduler.enqueue(JobDomain.KNOWLEDGE, "import", 2)
    assert knowledge.entered.wait(5)
    deadline = time.monotonic() + 5
    while _job(storage, JobDomain.KNOWLEDGE, 2).status is JobStatus.RUNNING and time.monotonic() < deadline:
        time.sleep(0.01)
    assert _job(storage, JobDomain.KNOWLEDGE, 2).status is JobStatus.SUCCEEDED
    assert _job(storage, JobDomain.ML, 1).status is JobStatus.QUEUED
    capacity_failed.clear()
    assert capacity_failed.wait(5)
    capacity_restored.set()
    assert scheduler.wait_idle(5)
    assert ml.runs == [1]
    assert _job(storage, JobDomain.ML, 1).status is JobStatus.SUCCEEDED


def test_queued_knowledge_index_rejects_cancel_and_finishes(storage: StorageContext) -> None:
    blocker = FakeHandler(JobDomain.KNOWLEDGE, kind="import")
    blocker.release.clear()
    scheduler = JobScheduler(storage.session_factory, [blocker])
    indexes = KnowledgeIndexService(
        session_factory=storage.session_factory,
        semantic_service=Mock(),
        embedding_service=Mock(),
        embedding_settings_source=Mock(),
        scheduler=scheduler,
    )
    scheduler.register_handler(KnowledgeIndexHandler(indexes))
    try:
        scheduler.start()
        scheduler.enqueue(JobDomain.KNOWLEDGE, "import", 1)
        assert blocker.entered.wait(5)
        task_id = indexes.enqueue_rebuild([KnowledgeIndexKind.KEYWORD], trigger="manual")
        assert not scheduler.capabilities(JobDomain.KNOWLEDGE, task_id).can_cancel
        assert not scheduler.request_cancel(JobDomain.KNOWLEDGE, task_id)
        assert _job(storage, JobDomain.KNOWLEDGE, task_id).status is JobStatus.QUEUED
        blocker.release.set()
        assert scheduler.wait_idle(5)
        assert indexes.job_outcome(task_id) == ("succeeded", None)
        assert _job(storage, JobDomain.KNOWLEDGE, task_id).status is JobStatus.SUCCEEDED
    finally:
        blocker.release.set()
        scheduler.shutdown()
        indexes.shutdown()


def test_cancel_is_scoped_to_domain_and_queued_work_never_runs(
    storage: StorageContext, scheduler_factory: SchedulerFactory,
) -> None:
    ml = FakeHandler()
    knowledge = FakeHandler(JobDomain.KNOWLEDGE)
    scheduler = scheduler_factory(ml, knowledge)
    scheduler.enqueue(JobDomain.ML, "fit", 1)
    scheduler.enqueue(JobDomain.KNOWLEDGE, "import", 1)
    assert scheduler.request_cancel(JobDomain.ML, 1)
    scheduler.start()
    assert scheduler.wait_idle(5)
    assert ml.runs == []
    assert ml.cancels == [1]
    assert knowledge.runs == [1]
    for domain in (JobDomain.ML, JobDomain.KNOWLEDGE):
        assert not scheduler.capabilities(domain, 1).can_cancel
        assert not scheduler.request_cancel(domain, 1)
    assert _job(storage, JobDomain.ML, 1).status is JobStatus.CANCELLED
    assert _job(storage, JobDomain.KNOWLEDGE, 1).status is JobStatus.SUCCEEDED


def test_cancel_running_work_persists_outcome_before_idle(
    storage: StorageContext, scheduler_factory: SchedulerFactory,
) -> None:
    handler = FakeHandler()
    handler.release.clear()
    scheduler = scheduler_factory(handler)
    scheduler.start()
    scheduler.enqueue(JobDomain.ML, "fit", 1)
    assert handler.entered.wait(5)
    assert scheduler.request_cancel(JobDomain.ML, 1)
    assert scheduler.wait_idle(5)
    assert _job(storage, JobDomain.ML, 1).status is JobStatus.CANCELLED
    assert not scheduler.request_cancel(JobDomain.ML, 1)
    assert handler.cancels == [1]


@pytest.mark.parametrize("domain,kind", [(JobDomain.ML, "fit"), (JobDomain.KNOWLEDGE, "import")])
def test_restart_only_offers_unfinished_work_to_the_owning_domain(
    storage: StorageContext, scheduler_factory: SchedulerFactory, domain: JobDomain, kind: str,
) -> None:
    class InterruptibleHandler(FakeHandler):
        def run(self, job: JobRow) -> JobOutcome:
            self.entered.set()
            assert scheduler._stop.wait(5), "Worker did not observe shutdown"
            raise JobInterrupted

    handler = InterruptibleHandler(domain)
    scheduler = scheduler_factory(handler)
    scheduler.start()
    scheduler.enqueue(domain, kind, 1)
    assert handler.entered.wait(5)
    scheduler.enqueue(domain, kind, 2)
    scheduler.enqueue(domain, kind, 3)
    assert scheduler.request_cancel(domain, 3)
    scheduler.shutdown()

    interrupted = {1: JobStatus.RUNNING, 2: JobStatus.QUEUED, 3: JobStatus.CANCELLED}
    assert {ref: _job(storage, domain, ref).status for ref in interrupted} == interrupted
    recovered = FakeHandler(domain, replay=domain is JobDomain.KNOWLEDGE)
    restarted = scheduler_factory(recovered)
    restarted.start()
    assert restarted.wait_idle(5)
    assert sorted(recovered.recovered_jobs) == [1, 2]
    assert not restarted.request_cancel(domain, 3)
    if domain is JobDomain.KNOWLEDGE:
        assert recovered.runs == [1, 2]
        assert _job(storage, domain, 1).status is JobStatus.SUCCEEDED
        assert _job(storage, domain, 2).status is JobStatus.SUCCEEDED
    else:
        assert recovered.runs == []
        assert {ref: _job(storage, domain, ref).status for ref in interrupted} == interrupted
    assert _job(storage, domain, 3).status is JobStatus.CANCELLED


def test_unexpected_interruption_fails_instead_of_waiting_for_restart(
    storage: StorageContext, scheduler_factory: SchedulerFactory,
) -> None:
    handler = FakeHandler(JobDomain.KNOWLEDGE)
    handler.error = JobInterrupted()
    scheduler = scheduler_factory(handler)
    scheduler.start()
    scheduler.enqueue(handler.domain, "import", 1)
    assert scheduler.wait_idle(5)
    failed = _job(storage, handler.domain, 1)
    assert failed.status is JobStatus.FAILED
    assert failed.finished_at is not None


def test_recovery_routes_only_owned_kinds_and_preserves_ml_orphans(
    storage: StorageContext, scheduler_factory: SchedulerFactory,
) -> None:
    ml = FakeHandler()
    imports = FakeHandler(JobDomain.KNOWLEDGE, kind="import", replay=True)
    index = FakeHandler(JobDomain.KNOWLEDGE, kind="index_build", replay=True)
    with storage.session_factory() as session:
        session.add_all(
            [
                JobRow(domain=JobDomain.ML, kind="fit", reference=1, status=JobStatus.RUNNING),
                JobRow(domain=JobDomain.KNOWLEDGE, kind="import", reference=2, status=JobStatus.RUNNING),
                JobRow(domain=JobDomain.KNOWLEDGE, kind="index_build", reference=3, status=JobStatus.QUEUED),
            ]
        )
        session.commit()
    scheduler = scheduler_factory(ml, imports, index)
    scheduler.start()
    scheduler.start()
    assert scheduler.wait_idle(5)
    assert ml.runs == []
    assert imports.recovered_jobs == imports.runs == [2]
    assert index.recovered_jobs == index.runs == [3]
    assert _job(storage, JobDomain.ML, 1).status is JobStatus.RUNNING


def test_new_work_is_not_starved_by_a_thousand_unarmed_orphans(
    storage: StorageContext, scheduler_factory: SchedulerFactory,
) -> None:
    with storage.session_factory() as session:
        session.add_all(
            [
                JobRow(domain=JobDomain.ML, kind="fit", reference=i, status=JobStatus.QUEUED)
                for i in range(1, 1002)
            ]
        )
        session.commit()
    handler = FakeHandler()
    scheduler = scheduler_factory(handler)
    scheduler.start()
    job_id = scheduler.enqueue(JobDomain.ML, "fit", 1002)
    assert scheduler.enqueue(JobDomain.ML, "fit", 1002) == job_id
    assert scheduler.wait_idle(5)
    assert handler.runs == [1002]
    assert _job(storage, JobDomain.ML, 1002).status is JobStatus.SUCCEEDED


def test_handler_failure_is_observable_and_does_not_block_later_work(
    storage: StorageContext, scheduler_factory: SchedulerFactory, caplog: pytest.LogCaptureFixture,
) -> None:
    handler = FakeHandler()
    handler.error = RuntimeError("domain work failed")
    scheduler = scheduler_factory(handler)
    scheduler.start()
    scheduler.enqueue(JobDomain.ML, "fit", 1)
    assert scheduler.wait_idle(5)
    failed = _job(storage, JobDomain.ML, 1)
    assert failed.status is JobStatus.FAILED
    assert failed.error_summary == "domain work failed"
    assert "domain work failed" in caplog.text
    handler.error = None
    scheduler.enqueue(JobDomain.ML, "fit", 2)
    assert scheduler.wait_idle(5)
    assert _job(storage, JobDomain.ML, 2).status is JobStatus.SUCCEEDED
