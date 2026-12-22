from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from .knowledge_indexes import IndexTrigger, KnowledgeIndexOverview, KnowledgeIndexRequests
from .knowledge_index_service import KnowledgeIndexService
from .knowledge_service import KnowledgeDocumentSummary, KnowledgeService
from .knowledge_task_query import KnowledgeTaskItem, KnowledgeTaskQueryService
from .vision_ocr import VisionOcrService
from .paddle_ocr import PaddleOcrDeploymentPort, PaddleOcrState, PaddleOcrStatus

if TYPE_CHECKING:
    from .knowledge_derivation_service import KnowledgeDerivationService
    from .knowledge_import_service import KnowledgeImportReceipt, KnowledgeImportService
    from .knowledge_task_logs import KnowledgeTaskLogEntry


class KnowledgeTaskActions:
    """知识库队列的操作入口。界面收集用户输入，任务归属决定重试哪一个处理阶段。"""

    def __init__(
        self, imports: KnowledgeImportService, derivation: KnowledgeDerivationService, indexes: KnowledgeIndexRequests,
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
            self._indexes.enqueue_rebuild(task.index_kinds, trigger=IndexTrigger.MANUAL)
        elif task.import_id is not None:
            if task.owner == "derivation":
                self._derivation.retry_for_import(task.import_id)
            else:
                self._imports.retry_import(task.import_id, password=password, source_path=source_path)

    def cancel(self, task: KnowledgeTaskItem) -> None:
        """按任务归属取消导入或向量组件下载。"""
        if task.owner == "index":
            self._indexes.cancel_download(task.owner_id)
        elif task.import_id is not None:
            self._imports.cancel_import(task.import_id)

    def read_import_logs(self, import_id: int) -> tuple[KnowledgeTaskLogEntry, ...]:
        return self._imports.read_import_logs(import_id)


class KnowledgeWorkspaceDocumentsState(StrEnum):
    READY = "ready"
    EMPTY = "empty"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class KnowledgeWorkspaceDocuments:
    state: KnowledgeWorkspaceDocumentsState
    items: tuple[KnowledgeDocumentSummary, ...]


@dataclass(frozen=True)
class KnowledgeWorkspaceStatus:
    has_active_work: bool
    ocr: PaddleOcrStatus
    indexes: KnowledgeIndexOverview | None


class KnowledgeWorkspaceService:
    """Serve independent, background-safe Workspace presentation projections."""

    def __init__(
        self,
        *,
        knowledge_service: KnowledgeService | None,
        task_query: KnowledgeTaskQueryService,
        index_service: KnowledgeIndexService | None,
        ocr_deployment: PaddleOcrDeploymentPort | None,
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
        documents = tuple(
            self._knowledge.list_documents(library_id=library_id)
            if self._knowledge is not None else ()
        )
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
            ocr = (
                PaddleOcrStatus(PaddleOcrState.READY, runtime_id="apple-vision")
                if VisionOcrService().is_ready()
                else PaddleOcrStatus(PaddleOcrState.NOT_INSTALLED, "service_unavailable")
            )
        else:
            ocr = self._ocr.workspace_status()
        indexes = self._indexes.status(library_id=library_id) if self._indexes else None
        return KnowledgeWorkspaceStatus(
            has_active_work=has_active_work or bool(indexes and indexes.active_task_id),
            ocr=ocr,
            indexes=indexes,
        )


__all__ = [
    "KnowledgeTaskActions",
    "KnowledgeWorkspaceDocuments",
    "KnowledgeWorkspaceDocumentsState",
    "KnowledgeWorkspaceService",
    "KnowledgeWorkspaceStatus",
]
