"""知识库索引的工作区请求和可观察状态，不依赖调度器或存储。"""

from __future__ import annotations

from collections.abc import Iterable
from concurrent.futures import Future
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from .embedding_service import EmbeddingProfile


class IndexTrigger(StrEnum):
    """同库排队任务合并时，手动强制重建优先于设置变更，最后是语料变更。"""

    MANUAL = "manual"
    SETTINGS_CHANGE = "settings_change"
    CORPUS_CHANGE = "corpus_change"


class KnowledgeIndexKind(StrEnum):
    KEYWORD = "keyword"
    TEXT_VECTOR = "text_vector"


@dataclass(frozen=True)
class KnowledgeIndexOverview:
    keyword_state: str
    text_vector_state: str
    vector_configured: bool
    unit_count: int
    estimated_vector_requests: int
    active_task_id: int | None
    active_task_status: str | None
    error_code: str | None


@dataclass(frozen=True)
class KnowledgeIndexTaskView:
    task_id: int
    index_kinds: tuple[str, ...]
    trigger: str
    status: str
    phase: str
    error_code: str | None
    error_summary: str | None


@dataclass(frozen=True)
class IndexRebuild:
    """排队和工作线程认领的同一份重建计划。合并保留索引声明顺序。"""

    kinds: tuple[KnowledgeIndexKind, ...]
    trigger: IndexTrigger

    @classmethod
    def from_request(cls, kinds: Iterable[str], trigger: str) -> IndexRebuild:
        selected = {KnowledgeIndexKind(kind) for kind in kinds}
        if not selected:
            raise ValueError("Knowledge index task must select a supported index.")
        return cls(tuple(kind for kind in KnowledgeIndexKind if kind in selected), IndexTrigger(trigger))

    def merge(self, incoming: IndexRebuild) -> IndexRebuild:
        causes = {self.trigger, incoming.trigger}
        trigger = next(cause for cause in IndexTrigger if cause in causes)
        return IndexRebuild.from_request((*self.kinds, *incoming.kinds), trigger)


class KnowledgeIndexRequests(Protocol):
    """工作区发起重建、取消下载和异步查询。任务认领、恢复与关闭属于运行时。"""

    def request_status(self, *, library_id: str = "global") -> Future[KnowledgeIndexOverview]:
        """异步读取状态。服务关闭后返回已取消的 Future。"""
        ...

    def needs_vector_rebuild(self, profile: EmbeddingProfile, *, library_id: str = "global") -> bool:
        """新配置与现有内容不兼容并且有内容可重建时返回 True。"""
        ...

    def cancel_download(self, task_id: int) -> None:
        """请求中止指定索引任务的向量组件下载。"""
        ...

    def enqueue_rebuild(
        self, index_kinds: Iterable[KnowledgeIndexKind | str], *, trigger: IndexTrigger, library_id: str = "global",
    ) -> int:
        """同库只合并仍在排队的任务，取索引种类并集并返回同一任务 ID。运行中另排。"""
        ...
