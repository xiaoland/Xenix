from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from sqlalchemy.orm import sessionmaker
from sqlmodel import Session

from ..exceptions import ValidationError
from .storage.models import utc_now
from .storage.repositories.knowledge import KnowledgeRepository


class CorpusChangeListener(Protocol):
    def notify_corpus_changed(self, library_id: str) -> int | None:
        """仅当仍有可检索内容且配置了向量模型时排队，返回新建或合并的任务 ID。"""
        ...


@dataclass(frozen=True)
class KnowledgeDocumentRemovalReceipt:
    document_id: int
    title: str
    vector_rebuild_task_id: int | None


class KnowledgeDocumentRemovalError(ValidationError):
    pass


class KnowledgeDocumentNotFound(KnowledgeDocumentRemovalError):
    def __init__(self) -> None:
        super().__init__(
            "The Knowledge document was not found.",
            error_code="knowledge_document_not_found",
            retryable=False,
        )


class KnowledgeDocumentBusy(KnowledgeDocumentRemovalError):
    def __init__(self) -> None:
        super().__init__(
            "The Knowledge document is still being imported or prepared.",
            error_code="knowledge_document_busy",
            retryable=True,
        )


class KnowledgeDocumentLifecycleService:
    """Own library-membership lifecycle commands for Knowledge documents."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        index_service: CorpusChangeListener | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._indexes = index_service
        self._repository = KnowledgeRepository()

    def remove_document(
        self,
        document_id: int,
        *,
        library_id: str = "global",
    ) -> KnowledgeDocumentRemovalReceipt:
        """仅停用指定库的成员资格，保留历史引用和文件。同内容重导可恢复。

        不存在或已停用抛 KnowledgeDocumentNotFound，在处理时抛 KnowledgeDocumentBusy。
        提交后才通知索引，通知失败不会撤销停用。
        """
        normalized_library_id = library_id.strip()

        with self._session_factory() as session:
            document = self._repository.get_document(
                session,
                document_id,
            )
            if (
                document is None
                or document.library_id != normalized_library_id
                or not document.active
            ):
                raise KnowledgeDocumentNotFound()
            title = document.title

            deactivated = self._repository.deactivate_document_membership(
                session,
                library_id=normalized_library_id,
                document_id=document_id,
                updated_at=utc_now(),
            )
            if not deactivated:
                if self._repository.document_has_active_work(
                    session,
                    document_id=document_id,
                ):
                    raise KnowledgeDocumentBusy()
                raise KnowledgeDocumentNotFound()
            session.commit()

        rebuild_task_id: int | None = None
        if self._indexes is not None:
            rebuild_task_id = self._indexes.notify_corpus_changed(
                normalized_library_id
            )
        return KnowledgeDocumentRemovalReceipt(
            document_id=document_id,
            title=title,
            vector_rebuild_task_id=rebuild_task_id,
        )


__all__ = [
    "KnowledgeDocumentBusy",
    "KnowledgeDocumentLifecycleService",
    "KnowledgeDocumentNotFound",
    "KnowledgeDocumentRemovalError",
    "KnowledgeDocumentRemovalReceipt",
]
