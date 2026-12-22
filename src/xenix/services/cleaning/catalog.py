"""清洗操作目录。元数据、列选择规则和执行时参数校验共享同一份定义。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal, NotRequired, TypedDict

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator
from pydantic import ValidationError as InputError

from ...exceptions import ValidationError


class Columns(StrEnum):
    """单列用 column_index 或 column_name，多列用 column_indexes 或 column_names，索引从零开始。"""

    NONE = ""
    ONE = "single_column"
    MANY = "multiple_columns"
    ALL_BY_DEFAULT = "multiple_columns?"


class Options(BaseModel):
    """列引用由当前中间表解析。此处只读取声明过的非列选项。"""

    model_config = ConfigDict(frozen=True, extra="ignore", allow_inf_nan=False)


class NormalizeNames(Options):
    style: Literal["snake_case"] = Field("snake_case", description="snake_case")
    ascii_lower: StrictBool = Field(True, description="boolean")


class DropDuplicates(Options):
    keep: Literal["first", "last", "false"] = Field("first", description="first|last|false")


class FillConstant(Options):
    value: Any


class DropSparse(Options):
    threshold: float = Field(ge=0, le=1, description="number 0..1")


class ConvertType(Options):
    target_type: Literal["numeric", "integer", "datetime", "text", "boolean"] = Field(
        description="numeric|integer|datetime|text|boolean",
    )
    date_format: str | None = Field(None, description="string")


class MapValues(Options):
    value_map: dict[str, Any] = Field(description="object")


class ValidationRule(Options):
    action: Literal["report_only", "drop_rows"] = Field("report_only", description="report_only|drop_rows")
    name: str | None = Field(None, description="string")


class NumericBound(ValidationRule):
    value: float = Field(description="number")


class AllowedValues(ValidationRule):
    values: list[Any] = Field(description="value[]")


class RegexRule(ValidationRule):
    value: str = Field(description="regex")


class ClipIqr(Options):
    multiplier: float = Field(1.5, gt=0, description="positive number")


class OneHot(Options):
    drop_first: StrictBool = Field(False, description="boolean")
    max_categories: int = Field(50, gt=0, description="positive integer")

    @field_validator("max_categories", mode="before")
    @classmethod
    def _reject_boolean_limit(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("max_categories must be an integer.")
        return value


class MinMax(Options):
    feature_range: tuple[float, float] = Field((0, 1), description="number[2]")

    @model_validator(mode="after")
    def _increasing_range(self) -> MinMax:
        if self.feature_range[0] >= self.feature_range[1]:
            raise ValueError("feature_range first value must be less than second value.")
        return self


@dataclass(frozen=True)
class Operation:
    """options 提供必填键、默认值和约束。改变列数的步骤之后，同批后续步骤必须用列名。"""

    name: str
    summary: str
    columns: Columns
    options: type[Options] = Options
    changes_columns: bool = False
    numeric_only: bool = False

    def parse_options(self, params: Mapping[str, object]) -> Options:
        try:
            return self.options.model_validate(params)
        except InputError as exc:
            error = exc.errors(include_input=False)[0]
            location = ".".join((self.name, "params", *map(str, error["loc"])))
            raise ValidationError(f"{location} {error['msg']}") from exc

    def parameter_hints(self) -> list[str]:
        hints = [self.columns.value] if self.columns is not Columns.NONE else []
        for key, field in self.options.model_fields.items():
            label = key if field.is_required() else key + "?"
            hint = f"{label}: {field.description}" if field.description else label
            if not field.is_required() and field.default is not None:
                hint += f" (default {field.default})"
            hints.append(hint)
        return hints


@dataclass(frozen=True)
class Group:
    summary: str
    operations: tuple[Operation, ...]


GROUPS = {
    "schema": Group("Normalize names", (
        Operation("schema.normalize_column_names", "Normalize names", Columns.NONE, NormalizeNames),
    )),
    "duplicates": Group("Drop duplicates", (
        Operation("duplicate.exact_rows", "Drop duplicates", Columns.NONE, DropDuplicates),
        Operation("duplicate.key_columns", "Drop key duplicates", Columns.MANY, DropDuplicates),
    )),
    "missing": Group("Fill/drop missing", (
        Operation("missing.fill_mean", "Fill mean on numeric columns with missing values", Columns.MANY),
        Operation("missing.fill_median", "Fill median on numeric columns with missing values", Columns.MANY),
        Operation("missing.fill_mode", "Fill mode", Columns.MANY),
        Operation("missing.fill_constant", "Fill constant", Columns.MANY, FillConstant),
        Operation("missing.forward_fill", "Forward-fill gaps", Columns.MANY),
        Operation("missing.drop_rows", "Drop missing rows", Columns.MANY),
        Operation("missing.drop_high_missing_columns", "Drop sparse columns", Columns.ALL_BY_DEFAULT, DropSparse, changes_columns=True),
    )),
    "types": Group("Convert types", (
        Operation("type.convert", "Convert type", Columns.ONE, ConvertType),
    )),
    "text": Group("Clean text", (
        Operation("text.trim", "Trim text", Columns.MANY),
        Operation("text.lowercase", "Lowercase", Columns.MANY),
        Operation("text.uppercase", "Uppercase", Columns.MANY),
        Operation("text.collapse_whitespace", "Collapse spaces", Columns.MANY),
        Operation("text.empty_to_null", "Empty to null", Columns.MANY),
        Operation("text.map_values", "Map text", Columns.MANY, MapValues),
    )),
    "validation": Group("Check values", (
        Operation("validation.not_null", "Find nulls", Columns.ONE, ValidationRule),
        Operation("validation.non_negative", "Find negatives", Columns.ONE, ValidationRule),
        Operation("validation.min", "Find below min", Columns.ONE, NumericBound),
        Operation("validation.max", "Find above max", Columns.ONE, NumericBound),
        Operation("validation.allowed_values", "Find disallowed", Columns.ONE, AllowedValues),
        Operation("validation.regex", "Find regex misses", Columns.ONE, RegexRule),
    )),
    "outliers": Group("Clip outliers", (
        Operation("outlier.clip_iqr", "Clip outliers by IQR", Columns.MANY, ClipIqr, numeric_only=True),
    )),
    "encoding": Group("One-hot encode", (
        Operation("encoding.one_hot", "One-hot encode", Columns.MANY, OneHot, changes_columns=True),
    )),
    "scaling": Group("Scale values", (
        Operation("scaling.minmax", "Scale to range", Columns.MANY, MinMax, numeric_only=True),
        Operation("scaling.standard", "Standardize", Columns.MANY, numeric_only=True),
    )),
}

OPERATIONS = {operation.name: operation for group in GROUPS.values() for operation in group.operations}


def cleaning_operation_group_names() -> tuple[str, ...]:
    """Return the stable, provider-advertised cleaning metadata group names."""
    return tuple(GROUPS)


class ColumnReference(TypedDict):
    index_base: Literal[0]
    names_only_after: list[str]
    single: str
    multiple: str


class OperationHint(TypedDict):
    operation: str
    summary: str
    params: list[str]


class GroupHint(TypedDict):
    group: str
    summary: str
    operations: list[OperationHint]


class InvalidGroup(TypedDict):
    group: str
    error_code: Literal["unknown_group"]


class CleaningMetadata(TypedDict):
    """Selected groups carry full hints. group_names always advertises the full catalog."""

    column_reference: ColumnReference
    groups: list[GroupHint]
    group_names: list[str]
    operation_count: int
    invalid_groups: NotRequired[list[InvalidGroup]]


def cleaning_operation_metadata(groups: list[str] | None = None) -> CleaningMetadata:
    """Return fresh routing hints; unknown groups are reported alongside valid ones."""
    names = list(dict.fromkeys(str(group or "").strip() for group in groups or ()))
    names = [name for name in names if name] or list(GROUPS)
    selected = [name for name in names if name in GROUPS]
    invalid = [name for name in names if name not in GROUPS]
    result: CleaningMetadata = {
        "column_reference": {
            "index_base": 0,
            "names_only_after": [op.name for op in OPERATIONS.values() if op.changes_columns],
            "single": "column_index preferred; column_name fallback; choose one",
            "multiple": "column_indexes preferred; column_names fallback; choose one",
        },
        "groups": [
            {
                "group": name,
                "summary": GROUPS[name].summary,
                "operations": [
                    {"operation": op.name, "summary": op.summary, "params": op.parameter_hints()}
                    for op in GROUPS[name].operations
                ],
            }
            for name in selected
        ],
        "group_names": list(GROUPS),
        "operation_count": sum(len(GROUPS[name].operations) for name in selected),
    }
    if invalid:
        result["invalid_groups"] = [{"group": name, "error_code": "unknown_group"} for name in invalid]
    return result
