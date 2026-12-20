from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path

from ...observability import record_counter, record_histogram, start_span
from .contracts import TaskLogEntry
from .execution import LocalMLWorkerRunner, SshMLWorkerRunner
from .operations import Operation
from .worker_settings import (
    MLWorkerConfig,
    MLWorkerKind,
    MLWorkerSettingsService,
)


class MLWorkerPool:
    """从 MLWorkerSettings.eligible_workers 中只选一个节点。没有合格节点时报错，全部满载时等待。

    先选占用率最低的节点，同负载时按权重、SSH 优先和节点编号排序。派发后失败由原任务报告，不换机重跑。
    """

    max_dispatch_threads = 32

    def __init__(
        self,
        settings_service: MLWorkerSettingsService,
        *,
        local_runner: LocalMLWorkerRunner | None = None,
    ) -> None:
        self._settings_service = settings_service
        self._local_runner = local_runner or LocalMLWorkerRunner()
        self._active_counts: dict[str, int] = {}
        self._lock = threading.Lock()

    @property
    def max_concurrent_tasks(self) -> int:
        settings = self._settings_service.load()
        enabled_workers = settings.eligible_workers()
        if not enabled_workers:
            return 1
        return max(1, min(settings.pool.max_concurrent_tasks, sum(worker.max_concurrent_tasks for worker in enabled_workers)))

    def run(
        self,
        operation: Operation,
        task_dir: Path,
        *,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> int:
        """返回进程退出码，0 表示可进入本地发布。执行器观察到取消时返回 -15，任务终态由 MLTaskService 裁定。"""
        dispatch_started_at = time.perf_counter()
        worker: MLWorkerConfig | None = None
        try:
            worker = self._acquire_worker()
            self._append_log(task_dir, "INFO", f"ML worker selected: {worker.display_name} ({worker.kind.value}).")
            attributes = {"ml.worker.kind": worker.kind.value}
            with start_span("ml.worker_dispatch", attributes):
                if worker.kind is MLWorkerKind.LOCAL:
                    return_code = self._local_runner.run(operation, task_dir, cancel_requested=cancel_requested)
                elif worker.kind is MLWorkerKind.SSH:
                    return_code = SshMLWorkerRunner(worker).run(operation, task_dir, cancel_requested=cancel_requested)
                else:
                    self._append_log(task_dir, "ERROR", f"Unsupported ML worker kind '{worker.kind.value}'.")
                    return_code = 1
            status = "succeeded" if return_code == 0 else "failed"
            record_counter("xenix.ml.worker_dispatch.count", attributes={**attributes, "status": status})
            record_histogram(
                "xenix.ml.worker_dispatch.duration",
                (time.perf_counter() - dispatch_started_at) * 1000,
                attributes={**attributes, "status": status},
                unit="ms",
            )
            return return_code
        finally:
            if worker is not None:
                self._release_worker(worker.id)

    def _acquire_worker(self) -> MLWorkerConfig:
        while True:
            settings = self._settings_service.load()
            eligible = settings.eligible_workers()
            if not eligible:
                raise RuntimeError("No ML workers are enabled and ready.")
            with self._lock:
                worker = self._select_worker_locked(eligible, settings.pool.max_concurrent_tasks)
                if worker is not None:
                    self._active_counts[worker.id] = self._active_counts.get(worker.id, 0) + 1
                    return worker
            time.sleep(0.1)

    def _release_worker(self, worker_id: str) -> None:
        with self._lock:
            count = self._active_counts.get(worker_id, 0)
            if count <= 1:
                self._active_counts.pop(worker_id, None)
            else:
                self._active_counts[worker_id] = count - 1

    def _select_worker_locked(self, eligible: list[MLWorkerConfig], capacity: int) -> MLWorkerConfig | None:
        if sum(self._active_counts.values()) >= capacity:
            return None
        available = (worker for worker in eligible if self._active_counts.get(worker.id, 0) < worker.max_concurrent_tasks)
        return min(
            available,
            default=None,
            key=lambda worker: (
                self._active_counts.get(worker.id, 0) / worker.max_concurrent_tasks,
                -worker.weight,
                0 if worker.kind is MLWorkerKind.SSH else 1,
                worker.id,
            ),
        )

    def _append_log(self, task_dir: Path, level: str, message: str) -> None:
        path = task_dir / "logs.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(TaskLogEntry(level=level, message=message).model_dump_json())
            handle.write("\n")
