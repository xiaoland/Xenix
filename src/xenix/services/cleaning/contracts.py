"""可跨工作进程传输的清洗请求与回执，不依赖 pandas。"""

from typing import Annotated, Any, Literal, NotRequired, TypedDict

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from ...exceptions import ValidationError
from .catalog import OPERATIONS, Operation


class CleanOperation(BaseModel):
    """工具与服务共用的单步请求。按 operation 在 OPERATIONS 查询列约束和选项类型。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    operation: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] = Field(
        description="Operation name from data.clean.metadata.",
    )
    params: dict[str, Any] = Field(
        default_factory=dict,
        description="Operation parameters for the current intermediate table. Select columns by names or indexes, not both.",
    )

    def definition(self) -> Operation:
        definition = OPERATIONS.get(self.operation)
        if definition is None:
            raise ValidationError(f"Unsupported cleaning operation '{self.operation}'.")
        return definition


class CleanDatasetInput(BaseModel):
    """依次作用于前一步的表。删稀疏列或独热编码后，即使实际列数未变也禁止继续传列索引。"""

    model_config = ConfigDict(extra="forbid")

    source_path: str
    name: str
    operations: list[CleanOperation] = Field(default_factory=list)


class ValidationResult(TypedDict):
    name: str
    column: str
    operation: str
    action: Literal["report_only", "drop_rows"]
    violations: int
    rows_removed: NotRequired[int]


class CleaningReport(TypedDict):
    """operations 记录实际变换，可能按列展开。验证规则单列在 validation_rules 中。"""

    row_count_before: int
    row_count_after: int
    rows_removed: int
    operations: list[dict[str, Any]]
    validation_rules: list[ValidationResult]
    warnings: list[str]
    no_op: bool


class CleanDatasetResult(BaseModel):
    """空步骤返回源文件并标记 no_op，否则返回新的 Parquet，数据集登记由调用者负责。"""

    output_path: str
    report: CleaningReport
