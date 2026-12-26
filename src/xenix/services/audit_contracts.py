"""Typed audit references and presentation; domain services retain result authority."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Annotated, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, StringConstraints

ExecutionRationale = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=12000)]
AuditMembership = Literal["generated", "referenced"]
AuditKind = Literal["dataset", "model", "artifact", "task"]


class AuditReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: AuditKind
    id: PositiveInt

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.id}"


class ExecutionOrigin(BaseModel):
    """Internal context supplied by the tool adapter, never provider-authored identity."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    thread_id: PositiveInt
    tool_call_message_id: PositiveInt | None = None
    explanation: ExecutionRationale
    submitted_parameters: dict[str, Any] = Field(default_factory=dict)


class ArtifactDerivation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[1] = 1
    operation: str
    origin: ExecutionOrigin
    inputs: list[AuditReference] = Field(default_factory=list)
    effective_parameters: dict[str, Any] = Field(default_factory=dict)


class CatalogScope(Enum):
    """未选中任何对象时用 EMPTY。只有应用级总览使用 ALL，包含来源会话已删除的记录。"""

    EMPTY = "empty"
    ALL = "all"


@dataclass(frozen=True)
class ThreadScope:
    """成果含本会话生成和明确引用的对象，生成优先。任务只含本会话发起的 ML 任务及自动评估。"""

    thread_id: int


@dataclass(frozen=True)
class ProjectScope:
    """成果跟随生成会话当前所在的项目。移动会话不改变数据集和任务本身的项目归属。"""

    project_id: int


type JobScope = CatalogScope | ThreadScope
type AuditScope = CatalogScope | ThreadScope | ProjectScope


class AuditSummary(BaseModel):
    reference: AuditReference
    title: str
    category: str
    created_at: datetime
    thread_id: int | None = None
    thread_title: str | None = None
    thread_available: bool = False
    task_id: int | None = None
    status: str | None = None
    interpretation_available: bool = False
    rationale: str | None = None
    membership: AuditMembership = "generated"


@dataclass(frozen=True, kw_only=True)
class OutputFilter:
    """只筛选当前范围内的成果。搜索匹配标题或引用键，不会扩大可见范围。"""

    membership: AuditMembership | None = None
    category: str = ""
    task_id: int | None = None
    search: str = ""

    def matches(self, summary: AuditSummary) -> bool:
        return (
            (self.membership is None or summary.membership == self.membership)
            and (not self.category or summary.category == self.category)
            and (self.task_id is None or summary.task_id == self.task_id)
            and self.search.strip().casefold() in f"{summary.title} {summary.reference.key}".casefold()
        )


class AuditExplanation(BaseModel):
    id: int
    text: str
    thread_id: int
    created_at: datetime
    evidence: list[AuditReference] = Field(default_factory=list)


class AuditInput(BaseModel):
    reference: AuditReference
    title: str
    role: str = ""


class AuditFile(BaseModel):
    artifact_id: int
    title: str
    available: bool


class AuditDetail(BaseModel):
    summary: AuditSummary
    inputs: list[AuditInput] = Field(default_factory=list)
    submitted_parameters: dict[str, Any] | None = None
    effective_parameters: dict[str, Any] | None = None
    selected_parameters: dict[str, Any] | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)
    files: list[AuditFile] = Field(default_factory=list)
    explanations: list[AuditExplanation] = Field(default_factory=list)


class AuditReader(Protocol):
    def list_outputs(
        self, scope: AuditScope, *, filters: OutputFilter | None = None, limit: int = 50, offset: int = 0,
    ) -> list[AuditSummary]: ...

    def get_detail(self, reference: AuditReference, *, thread_id: int | None = None) -> AuditDetail: ...
