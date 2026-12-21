"""Read a snapshot of the active job query off the GUI thread."""

from dataclasses import dataclass

from ..services.audit_contracts import JobScope
from ..services.job_service import JobDomain, JobItem, JobQueryService, JobStatus


@dataclass(frozen=True, kw_only=True)
class JobCatalogRequest:
    domain: JobDomain | None
    status: JobStatus | None
    search: str
    limit: int
    scope: JobScope

    def read(self, service: JobQueryService) -> list[JobItem]:
        return service.list_jobs(
            domain=self.domain, status=self.status, search=self.search, limit=self.limit, scope=self.scope,
        )
