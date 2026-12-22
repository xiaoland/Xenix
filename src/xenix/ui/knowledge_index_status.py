from __future__ import annotations

import logging

from concurrent.futures import CancelledError, Future

from PySide6.QtCore import QObject, Signal

from ..services.knowledge_indexes import (
    KnowledgeIndexOverview,
    KnowledgeIndexRequests,
)


class KnowledgeIndexStatusRequest(QObject):
    """Bridge a service-owned status Future back onto the Qt event loop.

    generation is a caller-supplied token echoed back in finished so the consumer
    can discard stale results. finished emits (self, generation, status) where
    status is a KnowledgeIndexOverview on success and the exception if the service raised.
    """

    finished = Signal(object, int, object)

    def __init__(self, generation: int) -> None:
        super().__init__()
        self._generation = generation
        self._future: Future[KnowledgeIndexOverview] | None = None

    def start(self, service: KnowledgeIndexRequests) -> None:
        if self._future is not None:
            raise RuntimeError("Knowledge index status request has already started.")
        future = service.request_status()
        self._future = future
        future.add_done_callback(self._on_done)

    def cancel(self) -> bool:
        """Keep a running read attached until it emits its generation's result."""
        future = self._future
        return future is None or future.cancel()

    def _on_done(self, future: Future[KnowledgeIndexOverview]) -> None:
        self._future = None
        status: KnowledgeIndexOverview | Exception
        try:
            status = future.result()
        except CancelledError:
            return
        except Exception as exc:
            logging.getLogger(__name__).exception("Background read failed")
            status = exc
        self.finished.emit(self, self._generation, status)


__all__ = ["KnowledgeIndexStatusRequest"]
