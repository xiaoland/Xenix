"""Read a snapshot of the active job query off the GUI thread."""

import logging
from dataclasses import dataclass

from PySide6.QtCore import QObject, QRunnable, Signal

from ..services.audit_contracts import JobScope
from ..services.job_service import JobDomain, JobItem, JobQueryService, JobStatus


@dataclass(frozen=True, kw_only=True)
class JobCatalogRequest:
    domain: JobDomain | None
    status: JobStatus | None
    search: str
    limit: int
    scope: JobScope


class _JobLoadSignals(QObject):
    finished = Signal(int, object)


class JobCatalogRead(QRunnable):
    def __init__(self, service: JobQueryService, generation: int, request: JobCatalogRequest) -> None:
        super().__init__()
        self._service = service
        self._generation = generation
        self._request = request
        self.signals = _JobLoadSignals()

    def run(self) -> None:
        query = self._request
        try:
            result: list[JobItem] | Exception = self._service.list_jobs(
                domain=query.domain,
                status=query.status,
                search=query.search,
                limit=query.limit,
                scope=query.scope,
            )
        except Exception as exc:
            logging.getLogger(__name__).exception("Background read failed")
            result = exc
        self.signals.finished.emit(self._generation, result)
