"""History sidebar data and its Agent Harness adapter."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from ...services.agent.harness_service import AgentHarnessService


@dataclass(frozen=True)
class HistoryThreadSummary:
    id: int
    title: str | None
    project_id: int | None = None


class HistoryPort(Protocol):
    def list_threads(self) -> Sequence[HistoryThreadSummary]: ...

    def rename_thread(self, thread_id: int, title: str | None) -> HistoryThreadSummary: ...

    def move_thread_to_project(self, thread_id: int, project_id: int | None) -> None: ...

    def delete_thread(self, thread_id: int) -> None: ...

    def has_title_provider(self) -> bool: ...

    def generate_thread_title(self, thread_id: int) -> str: ...


class HarnessHistoryAdapter:
    """Production adapter keeping Agent Harness outside the widget contract."""

    def __init__(self, service: AgentHarnessService) -> None:
        self._service = service

    def list_threads(self) -> Sequence[HistoryThreadSummary]:
        return tuple(
            HistoryThreadSummary(id=thread.id, title=thread.title, project_id=thread.project_id)
            for thread in self._service.list_threads()
        )

    def rename_thread(self, thread_id: int, title: str | None) -> HistoryThreadSummary:
        snapshot = self._service.rename_thread(thread_id, title)
        return HistoryThreadSummary(id=snapshot.thread.id, title=snapshot.thread.title, project_id=snapshot.thread.project_id)

    def move_thread_to_project(self, thread_id: int, project_id: int | None) -> None:
        self._service.move_thread_to_project(thread_id, project_id)

    def delete_thread(self, thread_id: int) -> None:
        self._service.delete_thread(thread_id)

    def has_title_provider(self) -> bool:
        return self._service.has_thread_title_provider()

    def generate_thread_title(self, thread_id: int) -> str:
        return self._service.generate_thread_title(thread_id)
