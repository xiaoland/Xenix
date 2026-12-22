from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass


class UpdateAdmissionError(RuntimeError):
    pass


@dataclass(frozen=True)
class ActivitySnapshot:
    accepting_work: bool
    active_count: int
    labels: tuple[str, ...]


class ApplicationActivityCoordinator:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._accepting_work = True
        self._active: dict[int, str] = {}
        self._next_id = 0

    def acquire_work(self, label: str) -> Callable[[], None]:
        """Admit work and return its release operation, callable from another thread."""
        with self._lock:
            if not self._accepting_work:
                raise UpdateAdmissionError("Xenix is preparing to apply an update and is not accepting new work.")
            self._next_id += 1
            lease_id = self._next_id
            self._active[lease_id] = label

        def release() -> None:
            with self._lock:
                self._active.pop(lease_id, None)

        return release

    @contextmanager
    def work(self, label: str) -> Iterator[None]:
        release = self.acquire_work(label)
        try:
            yield
        finally:
            release()

    def snapshot(self) -> ActivitySnapshot:
        with self._lock:
            return ActivitySnapshot(
                accepting_work=self._accepting_work,
                active_count=len(self._active),
                labels=tuple(sorted(self._active.values())),
            )

    def begin_update(self) -> None:
        """无活动工作时原子关闭准入，忙碌或已关闭则抛 UpdateAdmissionError。"""
        with self._lock:
            if not self._accepting_work:
                raise UpdateAdmissionError("An update handoff is already in progress.")
            if self._active:
                labels = ", ".join(sorted(set(self._active.values())))
                raise UpdateAdmissionError(f"Active work must finish before updating: {labels}.")
            self._accepting_work = False

    def cancel_update(self) -> None:
        """只用于安装器接手前的交接失败，恢复接受新工作。"""
        with self._lock:
            self._accepting_work = True


activity_coordinator = ApplicationActivityCoordinator()
