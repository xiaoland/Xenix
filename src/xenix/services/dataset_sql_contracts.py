"""查询和变换的可序列化边界。规划器、执行引擎和预处理进程共享相同的输入和回执。"""

from __future__ import annotations

from typing import Any, Literal, NotRequired, TypedDict

from pydantic import BaseModel, Field


ColumnReferenceMode = Literal["names", "indexes"]


class DatasetSqlBinding(BaseModel):
    """绑定本地 Parquet 或 Excel 快照。别名忽略大小写且必须唯一，路径不会进入变换报告。"""

    alias: str
    dataset_id: int
    source_path: str


class DatasetSqlInput(BaseModel):
    """至少绑定一个数据集。names 使用工具列名，indexes 将每张表投影为从 c0 开始的列。"""

    bindings: list[DatasetSqlBinding]
    sql: str
    column_reference: ColumnReferenceMode = "names"


class DataQueryInput(DatasetSqlInput):
    """单条只读 SELECT 或 WITH，预览 1 至 200 行。"""

    limit: int = 50


class DataTransformInput(DatasetSqlInput):
    """允许在临时库中执行多条语句。末条 SELECT 优先，否则读取名为 output 的关系。"""

    name: str


class SqlColumn(TypedDict):
    name: str
    type: str


class SqlValidation(TypedDict):
    """statement 为首个关键字。read_only、single_statement 表示校验策略，引用列表按词法匹配。"""

    statement: str
    read_only: bool
    single_statement: bool
    bindings: list[str]
    referenced_bindings: list[str]
    result_selection: NotRequired[Literal["final_query_or_output_relation"]]


class TransformSource(TypedDict):
    alias: str
    dataset_id: int


class TransformReport(TypedDict):
    row_count: int
    columns: list[SqlColumn]
    sql: str
    bindings: list[TransformSource]
    validation_summary: SqlValidation


class DataQueryResult(BaseModel):
    rows: list[dict[str, Any]] = Field(default_factory=list)
    columns: list[SqlColumn] = Field(default_factory=list)
    returned_row_count: int
    total_row_count: int
    limit: int
    truncated: bool
    validation_summary: SqlValidation


class DataTransformResult(BaseModel):
    output_path: str
    row_count: int
    columns: list[SqlColumn]
    validation_summary: SqlValidation
    transform_report: TransformReport
