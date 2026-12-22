"""清洗回执按 operation 区分，保留各变换的原始字段名。列名始终指向该步输入。"""

from typing import Annotated, Literal, NotRequired, TypedDict

from pydantic import Field


class ColumnRename(TypedDict):
    old: str
    new: str


class GeneratedName(TypedDict):
    column_index: int
    new: str


class DuplicateName(TypedDict):
    column_index: int
    base_name: str
    resolved_name: str


class NormalizedNames(TypedDict):
    operation: Literal["schema.normalize_column_names"]
    style: str
    ascii_lower: bool
    columns_changed: int
    mapping: list[ColumnRename]
    generated_empty_names: list[GeneratedName]
    duplicate_collisions: list[DuplicateName]


class RemovedRows(TypedDict):
    operation: Literal["duplicate.exact_rows", "duplicate.key_columns", "missing.drop_rows"]
    columns: NotRequired[list[str]]
    rows_removed: int


class FilledColumn(TypedDict):
    """仅有缺失值的列产生回执。前向填充不记录统一的填充值。"""

    operation: Literal[
        "missing.fill_mean", "missing.fill_median", "missing.fill_mode", "missing.fill_constant", "missing.forward_fill",
    ]
    column: str
    cells_filled: int
    resolved_fill_value: NotRequired[str | int | float | bool | None]


class RemovedColumns(TypedDict):
    operation: Literal["missing.drop_high_missing_columns"]
    threshold: float
    evaluated_columns: list[str]
    missing_ratios: dict[str, float]
    dropped_columns: list[str]
    columns_removed: int


class ConvertedColumn(TypedDict):
    operation: Literal["type.convert"]
    column: str
    target_type: str
    coerced_to_null: int


class ChangedText(TypedDict):
    operation: Literal[
        "text.trim", "text.lowercase", "text.uppercase", "text.collapse_whitespace", "text.empty_to_null", "text.map_values",
    ]
    column: str
    cells_changed: int


class ClipSummary(TypedDict):
    column: str
    q1: float | None
    q3: float | None
    iqr: float | None
    lower_bound: float | None
    upper_bound: float | None
    cells_clipped: int


class ClippedOutliers(TypedDict):
    operation: Literal["outlier.clip_iqr"]
    columns: list[str]
    multiplier: float
    columns_summary: list[ClipSummary]


class SkippedEncoding(TypedDict):
    column: str
    category_count: int
    max_categories: int
    reason: Literal["too_many_categories"]


class CategoryColumn(TypedDict):
    category: str
    column: str


class EncodingSummary(TypedDict):
    column: str
    category_count: int
    encoded_category_count: int
    drop_first: bool
    generated_columns: list[str]
    category_columns: list[CategoryColumn]


class EncodedColumns(TypedDict):
    operation: Literal["encoding.one_hot"]
    columns: list[str]
    drop_first: bool
    max_categories: int
    encoded_columns: list[str]
    skipped_columns: list[SkippedEncoding]
    columns_summary: list[EncodingSummary]


class RangeSummary(TypedDict):
    column: str
    original_min: float | None
    original_max: float | None
    target_min: float
    target_max: float
    scaled: bool


class ScaledColumns(TypedDict):
    operation: Literal["scaling.minmax"]
    columns: list[str]
    feature_range: list[float]
    columns_summary: list[RangeSummary]


class StandardizationSummary(TypedDict):
    column: str
    mean: float | None
    std: float | None
    scaled: bool


class StandardizedColumns(TypedDict):
    operation: Literal["scaling.standard"]
    columns: list[str]
    columns_summary: list[StandardizationSummary]


OperationResult = Annotated[
    NormalizedNames | RemovedRows | FilledColumn | RemovedColumns | ConvertedColumn | ChangedText
    | ClippedOutliers | EncodedColumns | ScaledColumns | StandardizedColumns,
    Field(discriminator="operation"),
]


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
    operations: list[OperationResult]
    validation_rules: list[ValidationResult]
    warnings: list[str]
    no_op: bool
