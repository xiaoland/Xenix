"""One UI-owned read channel with stale-delivery suppression and explicit cleanup."""

from collections.abc import Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal


class _Signals(QObject):
    finished = Signal(int, object)


class _Read(QRunnable):
    def __init__(self, generation: int, read: Callable[[], object]) -> None:
        super().__init__()
        self.generation = generation
        self.read = read
        self.signals = _Signals()

    def run(self) -> None:
        try:
            result = self.read()
        except Exception as exc:
            result = exc
        self.signals.finished.emit(self.generation, result)


class AsyncRead(QObject):
    """One active read plus one queued read. Signals deliver either the result or an exception.

    Submit a new query when the selection changes. Refresh the same query when polling.
    Invalidate on hide, then shut down before closing the underlying services.
    """

    loaded = Signal(object)

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._generation = 0
        self._closed = False
        self._running: _Read | None = None
        self._pending: tuple[int, Callable[[], object]] | None = None

    @property
    def busy(self) -> bool:
        return self._running is not None or self._pending is not None

    def submit(self, read: Callable[[], object]) -> None:
        """Replace the query. Suppress both in-flight and queued answers to the old one."""
        self.invalidate()
        self.refresh(read)

    def refresh(self, read: Callable[[], object]) -> None:
        """Coalesce polls without starving slow reads. A failure stops queued polls for that query."""
        if self._closed:
            return
        if self._running is not None:
            self._pending = (self._generation, read)
        else:
            self._pending = None
            self._start(self._generation, read)

    def _start(self, generation: int, read: Callable[[], object]) -> None:
        worker = _Read(generation, read)
        self._running = worker
        worker.signals.finished.connect(self._finished)
        self._pool.start(worker)

    def invalidate(self) -> None:
        self._generation += 1
        self._pending = None

    def _finished(self, generation: int, result: object) -> None:
        self._running = None
        if not self._closed and generation == self._generation:
            if isinstance(result, Exception):
                self._pending = None
            self.loaded.emit(result)
        if not self._closed and self._pending is not None and self._running is None:
            pending = self._pending
            self._pending = None
            self._start(*pending)

    def shutdown(self) -> None:
        self._closed = True
        self.invalidate()
        self._pool.waitForDone()
        self._running = None
