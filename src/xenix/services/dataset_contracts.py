"""数据登记、复用与溯源。跨界传递数据集 ID，托管文件的位置由 DatasetService 管理。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Protocol

from pydantic import StringConstraints
from sqlmodel import Field, SQLModel

if TYPE_CHECKING:
    import polars as pl

    from .storage.models import DatasetRow


RequiredDerivationText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1),
]


class DatasetDerivationSourceInput(SQLModel):
    dataset_id: int = Field(ge=1)
    alias: str | None = None


class DatasetDerivationInput(SQLModel):
    """没有输入的派生表示由 Agent 生成的数据，例如演示用的样例数据。"""

    operation_name: RequiredDerivationText
    inputs: list[DatasetDerivationSourceInput] = Field(default_factory=list)
    parameters_payload: dict[str, Any] = Field(default_factory=dict)
    agent_explanation: str | None = None
    tool_call_message_id: int | None = None
    origin_thread_id: int | None = None


class PublishDatasetInput(SQLModel):
    """发布已物化的派生结果。输入文件归生成方，登记的表和导出文件由工作区管理。"""

    output_path: Path
    name: RequiredDerivationText
    summary: str
    derivation: DatasetDerivationInput
    derived_from_dataset_id: int | None = None
    metadata_payload: dict[str, Any] = Field(default_factory=dict)


class PublishedDataset(SQLModel):
    """登记和导出均已完成。后续分析使用 dataset_id，用户打开文件使用 artifact_id。"""

    dataset_id: int
    artifact_id: int
    summary: str
    inspection: dict[str, Any]


class RegisterDatasetInput(SQLModel):
    """原文件导入保留来源。派生数据记录全部输入，兼容父表只能来自这组输入。"""

    source_path: str
    project_id: int | None = None
    name: str | None = None
    derived_from_dataset_id: int | None = None
    derivation: DatasetDerivationInput | None = None


class RenameDatasetInput(SQLModel):
    dataset_id: int
    new_name: str


class MaterializeManualApplyCsvInput(SQLModel):
    feature_columns: list[str]
    rows: list[dict[str, str | None]]


class ExportDatasetCopyInput(SQLModel):
    dataset_id: int
    destination_path: str
    csv_encoding: str = "utf-8"


class DatasetAttachmentInput(SQLModel):
    dataset_id: int
    name: str
    row_count: int
    column_count: int


class RegisteredDatasetAttachmentItem(SQLModel):
    dataset_id: int
    name: str
    file_name: str
    source_format: str
    row_count: int
    column_count: int
    preview_columns: list[str]


class RegisteredDatasetAttachment(RegisteredDatasetAttachmentItem):
    """datasets 按非空工作表的原顺序排列，顶层字段对应第一张表。"""

    datasets: list[RegisteredDatasetAttachmentItem] = Field(default_factory=list)


@dataclass(frozen=True, slots=True)
class RegisteredDatasetSummary:
    id: int
    name: str
    workbook_id: int | None
    sheet_name: str | None

    @classmethod
    def from_row(cls, row: DatasetRow) -> RegisteredDatasetSummary:
        return cls(row.id, row.name, row.workbook_id, row.sheet_name)


@dataclass(frozen=True, slots=True)
class DatasetSourcePresentation:
    """Read-only presentation of the original file behind an imported dataset.

    ``DatasetRow.source_path`` points at app-owned materialized Parquet and is
    intentionally not exposed here.  The source presentation is resolved from
    the ``DatasetImportRow`` provenance instead, so a stale original path can
    only make the local open action unavailable.
    """

    dataset_id: int
    source_group_id: int
    file_name: str
    open_path: str | None
    is_openable: bool
    original_path: str | None = None


class DatasetAuditInputPresentation(SQLModel):
    dataset_id: int
    name: str
    position: int
    alias: str | None = None


class DatasetAuditPresentation(SQLModel):
    dataset_id: int
    name: str
    generation: int
    operation_name: str
    parameters_payload: dict[str, Any] = Field(default_factory=dict)
    agent_explanation: str | None = None
    tool_call_message_id: int | None = None
    created_at: datetime
    inputs: list[DatasetAuditInputPresentation] = Field(default_factory=list)


class DatasetBrowser(Protocol):
    """检查栏只读登记摘要、有限预览和来源。选作附件不会复制数据集。"""

    def list_workspace_datasets(
        self, project_id: int | None, *, thread_id: int | None = None,
    ) -> list[RegisteredDatasetSummary]:
        """可附加数据的完整目录，按登记项目和会话引用取并集。两者均未选择时为空。"""
        ...

    def registered_dataset_summary(self, dataset_id: int) -> RegisteredDatasetSummary: ...
    def preview_dataset(self, dataset_id: int) -> pl.DataFrame: ...
    def resolve_dataset_source_presentation(self, dataset_id: int) -> DatasetSourcePresentation | None: ...
    def dataset_attachment(self, dataset_id: int) -> DatasetAttachmentInput: ...


class WorkspaceDatasets(DatasetBrowser, Protocol):
    """HTTP 上传可以一次登记多张表。文件落地、项目归属和派生历史由数据服务负责。"""

    def list_datasets(self, project_id: int | None = None) -> list[DatasetRow]: ...
    def register_dataset_attachment(self, input_data: RegisterDatasetInput) -> RegisteredDatasetAttachment: ...
