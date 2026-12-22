from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy.orm import sessionmaker
from sqlmodel import Session

from .knowledge_import_contracts import ImportCompletion
from .storage.models import KnowledgeDerivationRow, KnowledgeImportRow
from .storage.repositories.knowledge_tasks import ACTIVE_STATUSES, KnowledgeTaskRepository


@dataclass(frozen=True)
class KnowledgeTaskItem:
    reference: str
    kind: str
    target: str
    status: str
    phase: str
    trigger: str
    updated_at: datetime
    error_code: str | None
    owner: Literal["import", "derivation", "index"]
    owner_id: int
    import_id: int | None
    error_summary: str | None = None
    index_kinds: tuple[str, ...] = ()
    can_cancel: bool = False
    can_retry: bool = False
    can_view_log: bool = False
    can_view_details: bool = True

    @property
    def job_reference(self) -> int:
        """合并展示的导入沿用导入任务身份，即使当前可重试的是后续内容准备。"""
        if self.kind == "import":
            assert self.import_id is not None
            return self.import_id
        return self.owner_id


@dataclass(frozen=True)
class KnowledgeTaskSummary:
    active_count: int
    attention_count: int
    recent_count: int
    has_active_work: bool


class KnowledgeTaskQueryService:
    """Read-only presentation feed over existing Knowledge task authorities."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory
        self._repository = KnowledgeTaskRepository()

    def list_tasks(
        self,
        *,
        library_id: str = "global",
        limit: int | None = 200,
    ) -> list[KnowledgeTaskItem]:
        """先按导入和文档版本合并派生尝试，再按更新时间分页。limit=None 供全局任务筛选。"""
        bounded_limit = max(1, min(int(limit), 500)) if limit is not None else None
        with self._session_factory() as session:
            history = self._repository.history(session, library_id)

        derivations_by_import: dict[int, list[KnowledgeDerivationRow]] = {}
        derivations_by_generation: dict[tuple[int, int], list[KnowledgeDerivationRow]] = {}
        for row in history.derivations:
            if row.import_id:
                derivations_by_import.setdefault(row.import_id, []).append(row)
            derivations_by_generation.setdefault(
                (row.document_id, row.canonical_generation_id), []
            ).append(row)

        items: list[KnowledgeTaskItem] = []
        folded_derivation_ids: set[int] = set()
        for source in history.imports:
            attempts = sorted(
                derivations_by_import.get(source.id, ()), key=lambda item: (item.attempt_number, item.updated_at),
            )
            # An earlier success must stay attributable to its original import.
            folded = bool(attempts) and not any(item.status == "succeeded" for item in attempts[:-1])
            if folded:
                folded_derivation_ids.update(item.id for item in attempts)
            items.append(_import_item(source, attempts[-1] if folded else None))

        for attempts in derivations_by_generation.values():
            latest = max(attempts, key=lambda item: (item.attempt_number, item.updated_at))
            if latest.id in folded_derivation_ids:
                continue
            items.append(
                KnowledgeTaskItem(
                    reference=f"derivation:{latest.id}",
                    kind="content_preparation",
                    target=history.titles[latest.document_id],
                    status=latest.status,
                    phase=latest.phase,
                    trigger="compatibility" if latest.attempt_number > 1 else "system",
                    updated_at=latest.updated_at,
                    error_code=latest.error_code,
                    owner="derivation",
                    owner_id=latest.id,
                    import_id=latest.import_id,
                    error_summary=latest.error_summary,
                    can_retry=bool(latest.retryable and latest.import_id),
                    can_view_log=False,
                )
            )

        for index_task in history.indexes:
            downloading = index_task.status == "running" and index_task.phase.startswith("downloading_semantic_search ")
            target = _index_target(tuple(index_task.index_kinds_payload))
            if downloading:
                target += f" · {index_task.phase.partition(' ')[2]}"
            items.append(
                KnowledgeTaskItem(
                    reference=f"index:{index_task.id}",
                    kind="index_build",
                    target=target,
                    status=index_task.status,
                    phase=index_task.phase,
                    trigger=index_task.trigger,
                    updated_at=index_task.updated_at,
                    error_code=index_task.error_code,
                    owner="index",
                    owner_id=index_task.id,
                    import_id=None,
                    error_summary=index_task.error_summary,
                    index_kinds=tuple(index_task.index_kinds_payload),
                    can_cancel=downloading,
                    can_retry=index_task.status in {"failed", "cancelled"},
                    can_view_log=False,
                )
            )
        items.sort(key=lambda item: (item.updated_at, item.reference), reverse=True)
        return items[:bounded_limit]

    def summary(self, *, library_id: str = "global") -> KnowledgeTaskSummary:
        items = self.list_tasks(library_id=library_id, limit=200)
        return KnowledgeTaskSummary(
            active_count=sum(item.status in ACTIVE_STATUSES for item in items),
            attention_count=sum(item.status in {"failed", "needs_attention"} for item in items),
            recent_count=len(items),
            has_active_work=self.has_active_work(library_id=library_id),
        )

    def has_active_work(self, *, library_id: str = "global") -> bool:
        """独立的活跃性查询，既不加载历史也不依赖当前页。"""
        with self._session_factory() as session:
            return self._repository.has_active_work(session, library_id)


def _import_item(source: KnowledgeImportRow, attempt: KnowledgeDerivationRow | None) -> KnowledgeTaskItem:
    """展示成功导入的后续进度。只有可重试的派生失败才将重试指向内容准备。"""
    prepared = attempt if source.status in ImportCompletion else None
    current = prepared or source
    retry = prepared if prepared and prepared.retryable else None
    return KnowledgeTaskItem(
        reference=f"import:{source.id}",
        kind="import",
        target=source.original_file_name,
        status=current.status,
        phase=current.phase,
        trigger="user",
        updated_at=max(source.updated_at, attempt.updated_at) if attempt else source.updated_at,
        error_code=current.error_code,
        owner="derivation" if retry else "import",
        owner_id=retry.id if retry else source.id,
        import_id=source.id,
        error_summary=attempt.error_summary if attempt else source.error_summary,
        can_cancel=source.status in {"queued", "running"},
        can_retry=bool(source.retryable or retry),
        can_view_log=True,
    )


def _index_target(kinds: tuple[str, ...]) -> str:
    labels = {"keyword": "Keyword index", "text_vector": "Text vector index"}
    return " + ".join(labels.get(kind, kind) for kind in kinds) or "Knowledge indexes"


__all__ = ["KnowledgeTaskItem", "KnowledgeTaskQueryService", "KnowledgeTaskSummary"]
