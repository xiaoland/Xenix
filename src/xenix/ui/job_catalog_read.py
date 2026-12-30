"""Read a snapshot of the active job query off the GUI thread."""

from dataclasses import dataclass
from typing import Protocol

from ..services.audit_contracts import JobScope
from ..services.job_service import JobDomain, JobItem, JobStatus


class JobCatalogReader(Protocol):
    def list_jobs(
        self, *, domain: JobDomain | None, status: JobStatus | None, search: str, limit: int, scope: JobScope,
    ) -> list[JobItem]: ...


@dataclass(frozen=True, kw_only=True)
class JobCatalogRequest:
    domain: JobDomain | None
    status: JobStatus | None
    search: str
    limit: int
    scope: JobScope

    def read(self, service: JobCatalogReader) -> list[JobItem]:
        return service.list_jobs(
            domain=self.domain, status=self.status, search=self.search, limit=self.limit, scope=self.scope,
        )
