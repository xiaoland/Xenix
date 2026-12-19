from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from .knowledge_index_service import KnowledgeIndexOverview, KnowledgeIndexService
from .knowledge_service import KnowledgeDocumentSummary, KnowledgeService
from .knowledge_task_query import KnowledgeTaskItem, KnowledgeTaskQueryService, KnowledgeTaskSummary
from .paddle_ocr import PaddleOcrDeploymentService, PaddleOcrState, PaddleOcrStatus

if TYPE_CHECKING:
    from .knowledge_derivation_service import KnowledgeDerivationService
    from .knowledge_import_service import KnowledgeImportReceipt, KnowledgeImportService
    from .knowledge_task_logs import KnowledgeTaskLogEntry


class KnowledgeTaskActions:
    """知识库队列的操作入口。界面收集用户输入，任务归属决定重试哪一个处理阶段。"""

    def __init__(
        self, imports: KnowledgeImportService, derivation: KnowledgeDerivationService, indexes: KnowledgeIndexService,
    ) -> None:
        self._imports = imports
        self._derivation = derivation
        self._indexes = indexes

    def enqueue_file(self, source_path: Path) -> KnowledgeImportReceipt:
        return self._imports.enqueue_file(source_path)

    def retry(
        self, task: KnowledgeTaskItem, *, password: str | None = None, source_path: Path | None = None,
    ) -> None:
        """合并显示在导入行下的内容准备失败仅重做派生，不重新读取原文件。"""
        if task.owner == "index":
            self._indexes.enqueue_rebuild(task.index_kinds, trigger="manual")
        elif task.import_id is not None:
            if task.owner == "derivation":
                self._derivation.retry_for_import(task.import_id)
            else:
                self._imports.retry_import(task.import_id, password=password, source_path=source_path)

    def cancel_import(self, import_id: int) -> bool:
        return self._imports.cancel_import(import_id)

    def read_import_logs(self, import_id: int) -> tuple[KnowledgeTaskLogEntry, ...]:
        return self._imports.read_import_logs(import_id)


class KnowledgeWorkspaceDocumentsState(StrEnum):
    READY = "ready"
    EMPTY = "empty"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class KnowledgeWorkspaceDocument:
    document_id: int
    title: str
    source_format: str
    content_state: str
    imported_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class KnowledgeWorkspaceDocuments:
    state: KnowledgeWorkspaceDocumentsState
    items: tuple[KnowledgeWorkspaceDocument, ...]


@dataclass(frozen=True)
class KnowledgeWorkspaceStatus:
    has_active_work: bool
    ocr: PaddleOcrStatus
    indexes: KnowledgeIndexOverview | None


@dataclass(frozen=True)
class KnowledgeWorkspaceSnapshot:
    documents: tuple[KnowledgeDocumentSummary, ...]
    tasks: KnowledgeTaskSummary
    ocr: PaddleOcrStatus
    indexes: KnowledgeIndexOverview | None
    documents_available: bool = True

    @property
    def has_active_work(self) -> bool:
        return self.tasks.has_active_work or bool(
            self.indexes is not None and self.indexes.active_task_id
        )


class KnowledgeWorkspaceService:
    """Serve independent, background-safe Workspace presentation projections."""

    def __init__(
        self,
        *,
        knowledge_service: KnowledgeService | None,
        task_query: KnowledgeTaskQueryService,
        index_service: KnowledgeIndexService | None,
        ocr_deployment: PaddleOcrDeploymentService | None,
    ) -> None:
        self._knowledge = knowledge_service
        self._tasks = task_query
        self._indexes = index_service
        self._ocr = ocr_deployment

    def load_documents(
        self,
        *,
        library_id: str = "global",
    ) -> KnowledgeWorkspaceDocuments:
        summaries = tuple(
            self._knowledge.list_documents(library_id=library_id)
            if self._knowledge is not None else ()
        )
        documents = tuple(_workspace_document(summary) for summary in summaries)
        return KnowledgeWorkspaceDocuments(
            state=(
                KnowledgeWorkspaceDocumentsState.READY
                if documents
                else KnowledgeWorkspaceDocumentsState.EMPTY
            ),
            items=documents,
        )

    def load_status(
        self,
        *,
        library_id: str = "global",
    ) -> KnowledgeWorkspaceStatus:
        return self._status(library_id, self._tasks.has_active_work(library_id=library_id))

    def _status(self, library_id: str, has_active_work: bool) -> KnowledgeWorkspaceStatus:
        if self._ocr is None:
            ocr = PaddleOcrStatus(PaddleOcrState.NOT_INSTALLED, "service_unavailable")
        else:
            ocr = self._ocr.status_snapshot()
            if ocr.state is PaddleOcrState.CHECKING and not self._ocr.automatic:
                ocr = self._ocr.verify_active()
        indexes = self._indexes.status(library_id=library_id) if self._indexes else None
        return KnowledgeWorkspaceStatus(
            has_active_work=has_active_work or bool(indexes and indexes.active_task_id),
            ocr=ocr,
            indexes=indexes,
        )

    def snapshot(self, *, library_id: str = "global") -> KnowledgeWorkspaceSnapshot:
        """Compatibility aggregate for non-UI callers.

        The Workspace UI intentionally calls ``load_documents`` and ``load_status``
        independently so optional status work cannot withhold the document viewport.
        """

        documents = self.load_documents(library_id=library_id)
        tasks = self._tasks.summary(library_id=library_id)
        status = self._status(library_id, tasks.has_active_work)
        return KnowledgeWorkspaceSnapshot(
            documents=tuple(
                KnowledgeDocumentSummary(
                    document_id=document.document_id,
                    title=document.title,
                    source_format=document.source_format,
                    content_state=document.content_state,
                    imported_at=document.imported_at,
                    updated_at=document.updated_at,
                )
                for document in documents.items
            ),
            tasks=tasks,
            ocr=status.ocr,
            indexes=status.indexes,
            documents_available=(
                documents.state is not KnowledgeWorkspaceDocumentsState.UNAVAILABLE
            ),
        )


def _workspace_document(summary: KnowledgeDocumentSummary) -> KnowledgeWorkspaceDocument:
    return KnowledgeWorkspaceDocument(
        document_id=summary.document_id,
        title=summary.title,
        source_format=summary.source_format,
        content_state=summary.content_state,
        imported_at=summary.imported_at,
        updated_at=summary.updated_at,
    )


__all__ = [
    "KnowledgeTaskActions",
    "KnowledgeWorkspaceDocument",
    "KnowledgeWorkspaceDocuments",
    "KnowledgeWorkspaceDocumentsState",
    "KnowledgeWorkspaceService",
    "KnowledgeWorkspaceSnapshot",
    "KnowledgeWorkspaceStatus",
]
