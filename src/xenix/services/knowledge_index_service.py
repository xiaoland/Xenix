from __future__ import annotations

import logging
import math
import queue
import threading
import time
from collections.abc import Iterable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import sessionmaker

from .embedding_service import (
    EmbeddingService,
    EmbeddingProfile,
    EmbeddingSettingsSource,
    EmbeddingValidationError,
    ManagedEmbeddingError,
)
from .knowledge_indexes import (
    IndexRebuild,
    IndexTrigger,
    KnowledgeIndexKind,
    KnowledgeIndexOverview,
    KnowledgeIndexTaskView,
)
from .knowledge_semantic_service import KnowledgeSemanticService
from .storage.models import JobDomain, KnowledgeIndexTaskRow, utc_now
from .storage.repositories.knowledge_index import KnowledgeIndexRepository
from .vector_runtime import VectorRuntimeCancelled, VectorRuntimeUnavailable, ensure_vector_runtime

if TYPE_CHECKING:
    from .job_scheduler import JobScheduler

_STOP = object()
LOGGER = logging.getLogger(__name__)


class KnowledgeIndexService:
    """Own serialized, observable rebuilds of derived Knowledge indexes."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Any],
        semantic_service: KnowledgeSemanticService,
        embedding_service: EmbeddingService,
        embedding_settings_source: EmbeddingSettingsSource,
        start_worker: bool = True,
        scheduler: JobScheduler | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._semantic = semantic_service
        self._embedding = embedding_service
        self._embedding_settings = embedding_settings_source
        self._repository = KnowledgeIndexRepository()
        self._scheduler = scheduler
        self._queue: queue.Queue[int | object] = queue.Queue()
        self._status_executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="xenix-knowledge-status",
        )
        self._enqueue_lock = threading.Lock()
        self._downloads: dict[int, threading.Event] = {}
        self._status_requests_lock = threading.Lock()
        self._status_requests: set[Future[KnowledgeIndexOverview]] = set()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        if scheduler is None:
            pending = self.recover_pending()
            if start_worker:
                self._thread = threading.Thread(
                    target=self._worker_main,
                    name="xenix-knowledge-index",
                    daemon=True,
                )
                self._thread.start()
                for task_id in pending:
                    self._queue.put(task_id)

    def enqueue_rebuild(
        self,
        index_kinds: Iterable[KnowledgeIndexKind | str],
        *,
        trigger: IndexTrigger | str,
        library_id: str = "global",
    ) -> int:
        """在认领前合并请求。只有新建的任务才交给调度器，返回持久化任务 ID。"""
        request = IndexRebuild.from_request(index_kinds, trigger)
        with self._enqueue_lock:
            with self._session_factory() as session:
                queued = self._repository.list_index_tasks(
                    session,
                    library_id=library_id,
                    statuses=("queued",),
                )
                created = not queued
                if queued:
                    row = queued[0]
                    pending = IndexRebuild.from_request(row.index_kinds_payload, row.trigger)
                    merged = pending.merge(request)
                    row.index_kinds_payload = [kind.value for kind in merged.kinds]
                    row.trigger = merged.trigger.value
                    row.updated_at = utc_now()
                    self._repository.save_index_task(session, row)
                else:
                    row = KnowledgeIndexTaskRow(
                        library_id=library_id,
                        index_kinds_payload=[kind.value for kind in request.kinds],
                        trigger=request.trigger.value,
                        status="queued",
                        phase="queued",
                    )
                    self._repository.create_index_task(session, row)
                session.commit()
                task_id = row.id
        if created:
            self._submit(task_id)
        return task_id

    def notify_corpus_changed(self, library_id: str = "global") -> int | None:
        try:
            configured = self._embedding.freeze() is not None
        except EmbeddingValidationError:
            configured = False
        if not configured or not self.has_searchable_content(library_id=library_id):
            return None
        return self.enqueue_rebuild(
            (KnowledgeIndexKind.TEXT_VECTOR,),
            trigger=IndexTrigger.CORPUS_CHANGE,
            library_id=library_id,
        )

    def needs_vector_rebuild(
        self,
        profile: EmbeddingProfile,
        *,
        library_id: str = "global",
    ) -> bool:
        state = self._semantic.inspect_index(library_id=library_id, profile=profile)
        return state.unit_count > 0 and not state.ready and not state.runtime_unavailable

    def has_searchable_content(self, *, library_id: str = "global") -> bool:
        with self._session_factory() as session:
            current, _indexed = self._repository.keyword_index_counts(
                session,
                library_id=library_id,
            )
        return current > 0

    def status(self, *, library_id: str = "global") -> KnowledgeIndexOverview:
        with self._session_factory() as session:
            unit_count, indexed_count = self._repository.keyword_index_counts(
                session,
                library_id=library_id,
            )
            tasks = self._repository.list_index_tasks(
                session,
                library_id=library_id,
            )
        active_tasks = [task for task in tasks if task.status in {"queued", "running"}]
        active = active_tasks[0] if active_tasks else None
        latest_keyword_task = next(
            (
                task
                for task in tasks
                if KnowledgeIndexKind.KEYWORD.value in task.index_kinds_payload
                and task.status in {"succeeded", "failed"}
            ),
            None,
        )
        latest_vector_task = next(
            (
                task
                for task in tasks
                if KnowledgeIndexKind.TEXT_VECTOR.value in task.index_kinds_payload
                and task.status in {"succeeded", "failed"}
            ),
            None,
        )
        active_kinds = {kind for task in active_tasks for kind in task.index_kinds_payload}
        if KnowledgeIndexKind.KEYWORD.value in active_kinds:
            keyword_state = "building"
        elif unit_count == 0:
            keyword_state = "unavailable"
        elif indexed_count == unit_count:
            keyword_state = "ready"
        elif latest_keyword_task is not None and latest_keyword_task.status == "failed":
            keyword_state = "needs_attention"
        else:
            keyword_state = "needs_rebuild"

        runtime_unavailable = False
        if KnowledgeIndexKind.TEXT_VECTOR.value in active_kinds:
            vector_configured = self._semantic.is_configured()
            vector_state = "building"
        else:
            semantic = self._semantic.inspect_index(library_id=library_id)
            vector_configured = semantic.configured
            if not semantic.configured or semantic.unit_count == 0:
                vector_state = "unavailable"
            elif semantic.ready:
                vector_state = "ready"
            elif semantic.runtime_unavailable:
                runtime_unavailable = True
                vector_state = "needs_attention"
            elif (
                latest_vector_task is not None
                and latest_vector_task.status == "failed"
            ):
                vector_state = "needs_attention"
            else:
                vector_state = "needs_rebuild"

        relevant_failure = next(
            (
                task
                for task, state in (
                    (latest_keyword_task, keyword_state),
                    (latest_vector_task, vector_state),
                )
                if task is not None
                and task.status == "failed"
                and state == "needs_attention"
            ),
            None,
        )

        error_code = relevant_failure.error_code if relevant_failure is not None else None
        if error_code is None and runtime_unavailable:
            error_code = "knowledge_vector_runtime_unavailable"
        batch_size = max(1, self._embedding_settings.load().batch_size)
        return KnowledgeIndexOverview(
            keyword_state=keyword_state,
            text_vector_state=vector_state,
            vector_configured=vector_configured,
            unit_count=unit_count,
            estimated_vector_requests=(
                math.ceil(unit_count / batch_size)
                if vector_configured and unit_count
                else 0
            ),
            active_task_id=active.id if active is not None else None,
            active_task_status=active.status if active is not None else None,
            error_code=error_code,
        )

    def request_status(
        self,
        *,
        library_id: str = "global",
    ) -> Future[KnowledgeIndexOverview]:
        """Run a status read on the service-owned single-query lane."""
        with self._status_requests_lock:
            if self._stop.is_set():
                future: Future[KnowledgeIndexOverview] = Future()
                future.cancel()
                return future
            future = self._status_executor.submit(
                self.status,
                library_id=library_id,
            )
            self._status_requests.add(future)
        future.add_done_callback(self._forget_status_request)
        return future

    def list_tasks(
        self,
        *,
        library_id: str = "global",
    ) -> list[KnowledgeIndexTaskView]:
        with self._session_factory() as session:
            rows = self._repository.list_index_tasks(
                session,
                library_id=library_id,
            )
        return [_task_view(row) for row in rows]

    def rebuild_now(self, task_id: int) -> KnowledgeIndexTaskView:
        """同步执行已入队的任务。成功行可重读，执行失败由任务视图携带。"""
        # Claim the task under the same short lock used by enqueue/coalescing.
        # Otherwise a producer can merge a new kind into a still-queued row after
        # this worker has read its old payload, making metadata claim work that the
        # worker never performed.
        with self._enqueue_lock:
            with self._session_factory() as session:
                row = self._repository.get_index_task(session, task_id)
                if row is None:
                    raise ValueError("Knowledge index task does not exist.")
                if row.status == "succeeded":
                    return _task_view(row)
                if row.status not in {"queued", "running"}:
                    raise ValueError("Knowledge index task is not runnable.")
                row.status = "running"
                row.phase = "starting"
                row.updated_at = utc_now()
                self._repository.save_index_task(session, row)
                session.commit()
                plan = IndexRebuild.from_request(row.index_kinds_payload, row.trigger)
                library_id = row.library_id
        try:
            if KnowledgeIndexKind.KEYWORD in plan.kinds:
                self._set_phase(task_id, "rebuilding_keyword")
                with self._session_factory() as session:
                    self._repository.rebuild_keyword_index(
                        session,
                        library_id=library_id,
                    )
                    session.commit()
            generation_id: int | None = None
            profile_fingerprint: str | None = None
            corpus_fingerprint: str | None = None
            if KnowledgeIndexKind.TEXT_VECTOR in plan.kinds:
                self._set_phase(task_id, "rebuilding_text_vector")
                generation = self._semantic.rebuild_generation(
                    library_id=library_id,
                    force=plan.trigger is IndexTrigger.MANUAL,
                    prepare_runtime=lambda: self._prepare_runtime(task_id),
                )
                generation_id = generation.id
                profile_fingerprint = generation.profile_fingerprint
                corpus_fingerprint = generation.corpus_fingerprint
                current = self._semantic.inspect_index(library_id=library_id)
                if current.generation_id != generation.id:
                    raise RuntimeError(
                        "Knowledge corpus changed before the vector task completed."
                    )
            with self._session_factory() as session:
                row = self._repository.get_index_task(session, task_id)
                if row is None:
                    raise ValueError("Knowledge index task disappeared.")
                row.status = "succeeded"
                row.phase = "completed"
                row.profile_fingerprint = profile_fingerprint
                row.corpus_fingerprint = corpus_fingerprint
                row.vector_generation_id = generation_id
                row.error_code = None
                row.error_summary = None
                row.updated_at = utc_now()
                self._repository.save_index_task(session, row)
                session.commit()
                return _task_view(row)
        except Exception as exc:
            cancelled = isinstance(exc, VectorRuntimeCancelled)
            code, summary = (None, None) if cancelled else _safe_task_failure(exc)
            with self._session_factory() as session:
                row = self._repository.get_index_task(session, task_id)
                if row is None:
                    raise
                row.status = "cancelled" if cancelled else "failed"
                row.phase = row.status
                row.error_code = code
                row.error_summary = summary
                row.updated_at = utc_now()
                self._repository.save_index_task(session, row)
                session.commit()
                return _task_view(row)

    def can_cancel_download(self, task_id: int) -> bool:
        with self._enqueue_lock:
            return task_id in self._downloads

    def cancel_download(self, task_id: int) -> None:
        with self._enqueue_lock:
            event = self._downloads.get(task_id)
            if event is not None:
                event.set()

    def _prepare_runtime(self, task_id: int) -> None:
        cancel = threading.Event()
        last_percent = -1

        def progress(received: int, total: int) -> None:
            nonlocal last_percent
            percent = received * 100 // total
            if percent == last_percent:
                return
            last_percent = percent
            self._set_phase(task_id, f"downloading_semantic_search {percent}% · {total / 1_000_000:.1f} MB")

        with self._enqueue_lock:
            self._downloads[task_id] = cancel
        try:
            ensure_vector_runtime(
                progress=progress, cancelled=lambda: cancel.is_set() or self._stop.is_set(),
            )
        except VectorRuntimeUnavailable as exc:
            if cancel.is_set() or self._stop.is_set():
                raise VectorRuntimeCancelled() from exc
            raise
        finally:
            # Close cancellation before admitting any provider call. A click
            # accepted up to this point must win even if activation just ended.
            with self._enqueue_lock:
                del self._downloads[task_id]
        if cancel.is_set() or self._stop.is_set():
            raise VectorRuntimeCancelled()
        self._set_phase(task_id, "rebuilding_text_vector")

    def shutdown(self, *, timeout: float = 15.0) -> None:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._status_requests_lock:
            if self._stop.is_set():
                return
            self._stop.set()
            pending_status = tuple(self._status_requests)
        self._status_executor.shutdown(wait=False, cancel_futures=True)
        self._queue.put(_STOP)
        if self._thread is not None:
            self._thread.join(timeout=max(0.0, deadline - time.monotonic()))
        if pending_status:
            _done, not_done = wait(
                pending_status,
                timeout=max(0.0, deadline - time.monotonic()),
            )
            if not_done:
                LOGGER.warning(
                    "Knowledge index status shutdown exceeded %.1f seconds; "
                    "waiting for safe quiescence.",
                    max(0.0, timeout),
                )
        self._status_executor.shutdown(wait=True, cancel_futures=True)

    def _set_phase(self, task_id: int, phase: str) -> None:
        with self._session_factory() as session:
            row = self._repository.get_index_task(session, task_id)
            if row is None:
                raise ValueError("Knowledge index task does not exist.")
            row.phase = phase
            row.updated_at = utc_now()
            self._repository.save_index_task(session, row)
            session.commit()

    def _worker_main(self) -> None:
        while not self._stop.is_set():
            item = self._queue.get()
            try:
                if item is _STOP:
                    return
                assert isinstance(item, int)
                self.rebuild_now(item)
            finally:
                self._queue.task_done()

    def _forget_status_request(
        self,
        future: Future[KnowledgeIndexOverview],
    ) -> None:
        with self._status_requests_lock:
            self._status_requests.discard(future)

    def _submit(self, task_id: int) -> None:
        if self._scheduler is not None:
            self._scheduler.enqueue(JobDomain.KNOWLEDGE, "index_build", task_id)
        elif not self._stop.is_set():
            self._queue.put(task_id)

    def run_unit(self, task_id: int) -> None:
        self.rebuild_now(task_id)

    def job_outcome(self, task_id: int) -> tuple[str, str | None]:
        with self._session_factory() as session:
            row = self._repository.get_index_task(session, task_id)
            if row is None:
                return ("failed", "Knowledge index task is missing.")
            return (row.status, row.error_summary)

    def recover_pending(self) -> list[int]:
        pending: list[int] = []
        with self._session_factory() as session:
            rows = self._repository.list_index_tasks(
                session,
                library_id=None,
                statuses=("queued", "running"),
            )
            for row in reversed(rows):
                row.status = "queued"
                row.phase = "queued"
                row.updated_at = utc_now()
                self._repository.save_index_task(session, row)
                pending.append(row.id)
            session.commit()
        return pending


def _task_view(row: KnowledgeIndexTaskRow) -> KnowledgeIndexTaskView:
    return KnowledgeIndexTaskView(
        task_id=row.id,
        index_kinds=tuple(row.index_kinds_payload),
        trigger=row.trigger,
        status=row.status,
        phase=row.phase,
        error_code=row.error_code,
        error_summary=row.error_summary,
    )


def _safe_task_failure(exc: Exception) -> tuple[str, str]:
    if isinstance(exc, ManagedEmbeddingError):
        return exc.error_code or "embedding_unavailable", str(exc)
    if isinstance(exc, VectorRuntimeUnavailable):
        return (
            "knowledge_vector_runtime_unavailable",
            "The semantic search component is unavailable. Check your connection and retry.",
        )
    code = getattr(exc, "error_code", None)
    if not isinstance(code, str) or not code.startswith(("knowledge_", "embedding_")):
        return (
            "knowledge_index_rebuild_failed",
            "Knowledge index rebuild could not be completed.",
        )
    if code == "embedding_provider_http_error":
        details = getattr(exc, "error_details", {})
        status_code = details.get("status_code") if isinstance(details, dict) else None
        status = (
            f" (HTTP {status_code})"
            if isinstance(status_code, int) and not isinstance(status_code, bool)
            else ""
        )
        return (
            code,
            "Embedding provider rejected the request"
            f"{status}. Check the model and Batch size setting.",
        )
    if code == "embedding_provider_unavailable":
        return (
            code,
            "Embedding provider is unavailable. Check the endpoint and network connection.",
        )
    if code.startswith("embedding_"):
        return (
            code,
            "Embedding could not be completed. Check the Knowledge Base embedding settings.",
        )
    return code, "Knowledge index rebuild could not be completed."


__all__ = [
    "IndexTrigger",
    "KnowledgeIndexKind",
    "KnowledgeIndexOverview",
    "KnowledgeIndexService",
    "KnowledgeIndexTaskView",
]
