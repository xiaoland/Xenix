from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from sqlmodel import Session, col, select

from .runtime_activity import UpdateAdmissionError, activity_coordinator
from .storage.models import JobDomain, JobRow, JobStatus, utc_now


@dataclass(frozen=True)
class JobCapabilities:
    can_cancel: bool = False
    can_retry: bool = False
    can_view_log: bool = False

    def for_status(self, status: JobStatus) -> JobCapabilities:
        """处理器指定支持的操作，调度状态决定何时可执行。查看日志不受终态限制。"""
        return JobCapabilities(
            can_cancel=self.can_cancel and status in {JobStatus.QUEUED, JobStatus.RUNNING},
            can_retry=self.can_retry and status in {JobStatus.FAILED, JobStatus.CANCELLED},
            can_view_log=self.can_view_log,
        )


@dataclass(frozen=True)
class JobOutcome:
    """领域工作已结束。调度器写入终态后唤醒等待者，失败和取消同样会唤醒。"""

    status: JobStatus
    error_summary: str | None = None


class JobInterrupted(Exception):
    """Leave a running job to domain recovery when shutting down."""


@dataclass(frozen=True)
class JobDependency:
    """释放执行名额，等同域的前置任务结束后再次调用 run。处理器自行读取其结果。"""

    reference: int

    @property
    def phase(self) -> str:
        return f"waiting_for:{self.reference}"

    @classmethod
    def for_job(cls, job: JobRow) -> "JobDependency | None":
        if job.phase.startswith("waiting_for:"):
            return cls(int(job.phase.partition(":")[2]))
        return None


class JobActions(Protocol):
    """任务中心用领域和原始编号定位任务。接受取消请求后仍须从任务列表读取最终状态。"""

    def capabilities(self, domain: JobDomain, reference: int) -> JobCapabilities: ...
    def request_cancel(self, domain: JobDomain, reference: int) -> bool: ...
    def request_retry(self, domain: JobDomain, reference: int) -> bool: ...


@runtime_checkable
class RetryHandler(Protocol):
    def retry(self, job: JobRow) -> None: ...


class JobHandler(Protocol):
    """Domain adapter executed by the JobScheduler.

    The scheduler owns queueing, dispatch, concurrency, and JobRow status. A
    handler owns its domain row lifecycle. Return JobOutcome to finish,
    JobDependency to suspend, or raise JobInterrupted during shutdown to
    leave the decision to the domain's next recover call.
    """

    @property
    def domain(self) -> JobDomain: ...

    @property
    def kind(self) -> str | None: ...

    @property
    def concurrency_limit(self) -> int: ...

    def recover(self, session: Session, jobs: list[JobRow]) -> list[int]:
        """Reconcile queued/running jobs after restart; return references to dispatch."""
        ...

    def run(self, job: JobRow) -> JobOutcome | JobDependency:
        """Return a terminal outcome or yield until a prerequisite finishes."""
        ...

    def request_cancel(self, job: JobRow) -> None:
        """Signal the domain to cancel this job's work."""
        ...

    def capabilities(self, job: JobRow) -> JobCapabilities:
        """Describe which management actions this job supports."""
        ...


LOGGER = logging.getLogger(__name__)
_TERMINAL_STATUSES = {JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED}
_DISPATCH_RETRY_DELAY = 0.2


class JobScheduler:
    """Cross-domain job scheduler: owns the queue, dispatch, and lifecycle vocabulary."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        handlers: Iterable[JobHandler],
    ) -> None:
        self._session_factory = session_factory
        self._handlers: dict[tuple[JobDomain, str | None], JobHandler] = {}
        self._lock = threading.Condition()
        self._stop = threading.Event()
        self._armed: set[tuple[JobDomain, int]] = set()
        self._waiting: dict[tuple[JobDomain, int], int] = {}
        self._cancelling: set[tuple[JobDomain, int]] = set()
        self._active_counts: dict[JobDomain, int] = {}
        self._dispatch_thread: threading.Thread | None = None
        self._worker_threads: set[threading.Thread] = set()
        for handler in handlers:
            self.register_handler(handler)

    def register_handler(self, handler: JobHandler) -> None:
        """Register a kind before start; ``kind=None`` owns the whole domain.

        Registration is frozen at start so recovery sees the complete graph.
        Multiple kinds share their domain's concurrency budget.
        """
        with self._lock:
            if self._dispatch_thread is not None or self._stop.is_set():
                raise RuntimeError("Job handlers must be registered before scheduler start.")
            key = (handler.domain, handler.kind)
            if key in self._handlers:
                if self._handlers[key] is handler:
                    return
                raise ValueError(f"Job handler already registered for {key!r}.")
            if any(
                domain == handler.domain and (kind is None or handler.kind is None) for domain, kind in self._handlers
            ):
                raise ValueError(f"Job handler overlaps the domain owner for {handler.domain.value!r}.")
            self._handlers[key] = handler
            self._active_counts.setdefault(handler.domain, 0)

    def start(self) -> None:
        """Recover persisted jobs, then begin dispatching armed queued work."""
        with self._lock:
            if self._stop.is_set():
                raise RuntimeError("A stopped JobScheduler cannot be restarted.")
            if self._dispatch_thread is not None:
                return
            for handler in self._handlers.values():
                self._recover_handler(handler)
            self._dispatch_thread = threading.Thread(
                target=self._dispatch_loop,
                name="xenix-job-dispatcher",
                daemon=True,
            )
            self._dispatch_thread.start()

    def enqueue(
        self,
        domain: JobDomain,
        kind: str,
        reference: int,
        *,
        phase: str = "queued",
        error_summary: str | None = None,
    ) -> int:
        """Register a unit of domain work as a queued job and arm it for dispatch."""
        # Serialize registration and claim/cancel in this process. The database
        # constraint remains the durable authority for (domain, reference).
        with self._lock, self._session_factory() as session:
            if self._stop.is_set():
                raise RuntimeError("Cannot enqueue work after scheduler shutdown.")
            if self._handler_for(domain, kind) is None:
                raise ValueError(f"No job handler registered for {domain.value!r}/{kind!r}.")
            existing = session.exec(
                select(JobRow).where(
                    JobRow.domain == domain,
                    JobRow.reference == reference,
                )
            ).first()
            if existing is not None:
                if existing.kind != kind:
                    raise ValueError("A job reference cannot change its kind.")
                return existing.id
            job = JobRow(
                domain=domain,
                kind=kind,
                reference=reference,
                status=JobStatus.QUEUED,
                phase=phase,
                error_summary=error_summary,
                created_at=utc_now(),
                updated_at=utc_now(),
            )
            session.add(job)
            session.commit()
            self._armed.add((domain, reference))
            self._lock.notify_all()
        return job.id

    def capabilities(self, domain: JobDomain, reference: int) -> JobCapabilities:
        """Return the management capabilities for a specific job."""
        with self._session_factory() as session:
            job = self._find(session, domain, reference)
            if job is None:
                return JobCapabilities()
            handler = self._handler_for(domain, job.kind)
            return handler.capabilities(job).for_status(job.status) if handler is not None else JobCapabilities()

    def request_retry(self, domain: JobDomain, reference: int) -> bool:
        with self._session_factory() as session:
            job = self._find(session, domain, reference)
            if job is None:
                return False
            handler = self._handler_for(domain, job.kind)
            if not isinstance(handler, RetryHandler) or not handler.capabilities(job).for_status(job.status).can_retry:
                return False
        handler.retry(job)
        return True

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    @contextmanager
    def external_io(self, domain: JobDomain) -> Iterator[None]:
        """Keep the worker tracked, but release its slot during independent I/O."""
        with self._lock:
            self._active_counts[domain] -= 1
            self._lock.notify_all()
        try:
            yield
        finally:
            with self._lock:
                self._active_counts[domain] += 1

    def report_phase(self, domain: JobDomain, reference: int, phase: str) -> None:
        with self._session_factory() as session:
            job = self._find(session, domain, reference)
            if job is not None and job.status is JobStatus.RUNNING:
                job.phase = phase
                job.updated_at = utc_now()
                session.commit()

    def request_cancel(self, domain: JobDomain, reference: int) -> bool:
        """Route a supported cancellation and leave other work runnable."""
        with self._lock, self._session_factory() as session:
            job = self._find(session, domain, reference)
            if job is None:
                return False
            handler = self._handler_for(domain, job.kind)
            if handler is None or not handler.capabilities(job).for_status(job.status).can_cancel:
                return False
            if job.status is JobStatus.QUEUED:
                job.status = JobStatus.CANCELLED
                job.updated_at = utc_now()
                job.finished_at = utc_now()
                session.add(job)
                self._armed.discard((domain, reference))
            session.commit()
            if job.status is JobStatus.RUNNING:
                # A worker can be handing a dependency to _suspend while its
                # domain is accepting cancellation. Don't park it in that gap.
                self._cancelling.add((domain, reference))
            self._lock.notify_all()
        handler.request_cancel(job)
        with self._lock:
            if (domain, reference) in self._waiting:
                del self._waiting[domain, reference]
                self._armed.add((domain, reference))
                self._lock.notify_all()
            if job.status is JobStatus.CANCELLED:
                self._wake_dependents(domain, reference)
        return True

    def wait_idle(self, timeout: float | None = None) -> bool:
        """Wait for admitted workers and their runnable queue to become idle.

        Return False on timeout. Worker finalization precedes idle, but callers
        still inspect the persisted outcome to distinguish success from failure.
        Persisted jobs deliberately left unarmed by recovery do not prevent idle.
        This is a snapshot of quiescence, not a ban on later enqueue calls.
        """
        with self._lock:
            return self._lock.wait_for(
                lambda: not self._armed and not self._worker_threads and not self._waiting,
                timeout=timeout,
            )

    def shutdown(self) -> None:
        with self._lock:
            self._stop.set()
            self._lock.notify_all()
            workers = tuple(self._worker_threads)
        deadline = time.monotonic() + 5.0
        if self._dispatch_thread is not None:
            self._dispatch_thread.join(timeout=max(0.0, deadline - time.monotonic()))
        for worker in workers:
            worker.join(timeout=max(0.0, deadline - time.monotonic()))
        pending = [worker.name for worker in workers if worker.is_alive()]
        if pending:
            LOGGER.warning("Job workers still running at shutdown: %s", pending)

    def _recover_handler(self, handler: JobHandler) -> None:
        with self._session_factory() as session:
            statement = select(JobRow).where(
                JobRow.domain == handler.domain,
                col(JobRow.status).in_([JobStatus.QUEUED, JobStatus.RUNNING]),
            )
            if handler.kind is not None:
                statement = statement.where(JobRow.kind == handler.kind)
            jobs = list(session.exec(statement))
            requeue = handler.recover(session, jobs)
            session.commit()
        self._armed.update((handler.domain, reference) for reference in requeue)

    def _dispatch_loop(self) -> None:
        # Test and wait under the same condition: enqueue/finish cannot lose a
        # wakeup between finding no work and sleeping. Idle needs no DB polling.
        retry_at: dict[JobDomain, float] = {}
        with self._lock:
            while not self._stop.is_set():
                try:
                    self._dispatch_once(retry_at)
                    timeout = None
                    if retry_at:
                        timeout = max(0.0, min(retry_at.values()) - time.monotonic())
                except Exception:
                    LOGGER.exception("Job dispatch failed; retrying after a short delay")
                    timeout = _DISPATCH_RETRY_DELAY
                self._lock.wait(timeout=timeout)

    def _dispatch_once(self, retry_at: dict[JobDomain, float]) -> None:
        for domain in self._active_counts:
            if retry_at.get(domain, 0.0) > time.monotonic():
                continue
            retry_at.pop(domain, None)
            if not any(armed_domain == domain for armed_domain, _ in self._armed):
                continue
            try:
                limit = min(handler.concurrency_limit for handler in self._handlers.values() if handler.domain == domain)
            except Exception:
                LOGGER.exception("Unable to read %s job concurrency limit; retrying", domain.value)
                retry_at[domain] = time.monotonic() + _DISPATCH_RETRY_DELAY
                continue
            while self._active_counts[domain] < limit:
                try:
                    if not self._dispatch_next(domain):
                        break
                except UpdateAdmissionError:
                    retry_at[domain] = time.monotonic() + _DISPATCH_RETRY_DELAY
                    break

    def _dispatch_next(self, domain: JobDomain) -> bool:
        with self._session_factory() as session, ExitStack() as startup:
            references = [reference for armed_domain, reference in self._armed if armed_domain == domain]
            if not references:
                return False
            row = session.exec(
                select(JobRow)
                .where(
                    JobRow.domain == domain,
                    col(JobRow.status).in_([JobStatus.QUEUED, JobStatus.RUNNING]),
                    col(JobRow.reference).in_(references),
                )
                .order_by(col(JobRow.created_at), col(JobRow.id))
                .limit(1)
            ).first()
            if row is None:
                self._armed.difference_update((domain, reference) for reference in references)
                return False
            handler = self._handler_for(domain, row.kind)
            assert handler is not None
            release_work = None
            if domain is JobDomain.ML:
                release_work = activity_coordinator.acquire_work(f"ml:{row.reference}")
                startup.callback(release_work)
            previous_status = row.status
            row.status = JobStatus.RUNNING
            row.started_at = row.started_at or utc_now()
            row.updated_at = utc_now()
            session.add(row)
            session.commit()
            try:
                self._start_worker(handler, row, release_work)
            except RuntimeError:
                row.status = previous_status
                if previous_status is JobStatus.QUEUED:
                    row.started_at = None
                row.updated_at = utc_now()
                session.add(row)
                session.commit()
                raise
            startup.pop_all()  # The worker now releases admission after recording the outcome.
            self._armed.discard((domain, row.reference))
            return True

    def _start_worker(self, handler: JobHandler, job: JobRow, release_work: Callable[[], None] | None) -> None:
        worker = threading.Thread(
            target=self._run_worker,
            args=(handler, job.domain, job.reference, release_work),
            name=f"xenix-job-{job.reference}",
            daemon=True,
        )
        worker.start()
        self._worker_threads.add(worker)
        self._active_counts[handler.domain] += 1

    def _run_worker(
        self,
        handler: JobHandler,
        domain: JobDomain,
        reference: int,
        release_work: Callable[[], None] | None,
    ) -> None:
        try:
            with self._session_factory() as session:
                job = self._find(session, domain, reference)
                if job is None:
                    return
            try:
                outcome = handler.run(job)
                if isinstance(outcome, JobDependency):
                    self._suspend(domain, reference, outcome)
                    return
                if outcome.status not in _TERMINAL_STATUSES:
                    raise ValueError(f"Job handler returned nonterminal outcome {outcome.status.value!r}.")
            except JobInterrupted:
                if self.stopping:
                    return
                outcome = JobOutcome(JobStatus.FAILED, "Unexpected job interruption.")
            except Exception as exc:
                LOGGER.exception("Job handler failed: %s/%s", domain.value, reference)
                outcome = JobOutcome(status=JobStatus.FAILED, error_summary=str(exc))
            self._record_outcome(domain, reference, outcome)
            with self._lock:
                self._wake_dependents(domain, reference)
        except Exception:
            LOGGER.exception("Unable to persist job outcome: %s/%s", domain.value, reference)
        finally:
            with self._lock:
                if release_work is not None:
                    release_work()
                self._cancelling.discard((domain, reference))
                self._active_counts[domain] -= 1
                self._worker_threads.discard(threading.current_thread())
                self._lock.notify_all()

    def _suspend(self, domain: JobDomain, reference: int, dependency: JobDependency) -> None:
        # Registration and completion share the dispatcher lock. A prerequisite
        # can already have finished while the import worker was exiting.
        with self._lock, self._session_factory() as session:
            prerequisite = self._find(session, domain, dependency.reference)
            if prerequisite is None or prerequisite.reference == reference:
                raise ValueError("Invalid job dependency.")
            job = self._find(session, domain, reference)
            assert job is not None
            job.phase = dependency.phase
            job.updated_at = utc_now()
            session.commit()
            if prerequisite.status in _TERMINAL_STATUSES or (domain, reference) in self._cancelling:
                self._armed.add((domain, reference))
            else:
                self._waiting[domain, reference] = dependency.reference

    def _wake_dependents(self, domain: JobDomain, reference: int) -> None:
        for key, dependency in tuple(self._waiting.items()):
            if key[0] == domain and dependency == reference:
                del self._waiting[key]
                self._armed.add(key)
        self._lock.notify_all()

    def _record_outcome(self, domain: JobDomain, reference: int, outcome: JobOutcome) -> None:
        while True:
            try:
                with self._session_factory() as session:
                    job = self._find(session, domain, reference)
                    if job is None:
                        return
                    job.status = outcome.status
                    job.error_summary = outcome.error_summary
                    job.finished_at = utc_now()
                    job.updated_at = utc_now()
                    session.add(job)
                    session.commit()
                return
            except OperationalError as exc:
                # Extended SQLite codes retain the primary result in the low byte.
                code = getattr(exc.orig, "sqlite_errorcode", 0) & 0xFF
                if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or self._stop.wait(_DISPATCH_RETRY_DELAY):
                    raise
                LOGGER.debug("Retrying locked job outcome: %s/%s", domain.value, reference)

    def _handler_for(self, domain: JobDomain, kind: str) -> JobHandler | None:
        return self._handlers.get((domain, kind)) or self._handlers.get((domain, None))

    @staticmethod
    def _find(
        session: Session,
        domain: JobDomain,
        reference: int,
    ) -> JobRow | None:
        return session.exec(
            select(JobRow).where(
                JobRow.domain == domain,
                JobRow.reference == reference,
            )
        ).first()


__all__ = [
    "JobCapabilities",
    "JobDependency",
    "JobHandler",
    "JobInterrupted",
    "JobOutcome",
    "JobScheduler",
]
