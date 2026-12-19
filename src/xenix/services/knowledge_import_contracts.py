"""Knowledge import outcomes shared by callers, the job feed, and the import worker."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal


class ImportCompletion(StrEnum):
    """导入的成功终态。REUSED 复用原文档，只有 RETRIEVAL_READY 同时记录了可检索状态。"""

    CANONICAL_READY = "canonical_ready"
    RETRIEVAL_READY = "retrieval_ready"
    REUSED = "reused"


UNSUCCESSFUL_IMPORT_STATUSES = frozenset({"needs_attention", "failed", "cancelled"})
TERMINAL_IMPORT_STATUSES = UNSUCCESSFUL_IMPORT_STATUSES.union(ImportCompletion)


@dataclass(frozen=True)
class KnowledgeImportReceipt:
    import_id: int
    status: str
    reused_existing: bool


@dataclass(frozen=True)
class KnowledgeImportResult:
    """导入成功即有规范内容。检索派生单独运行，按 import_id 查询 KnowledgeDerivationService.status_for_import。"""

    import_id: int
    document_id: int
    source_artifact_id: int | None
    source_sha256: str
    canonical_path: str | None
    canonical_generation_id: int | None
    status: ImportCompletion
    reused_existing: bool
    canonical_ready: Literal[True] = True


@dataclass(frozen=True)
class KnowledgeImportView:
    import_id: int
    file_name: str
    source_format: str
    status: str
    phase: str
    attempt_number: int
    document_id: int | None
    canonical_generation_id: int | None
    reused_existing: bool
    error_code: str | None
    error_summary: str | None
    retryable: bool
    cancel_requested: bool
