"""数据集 SQL 入口。查询返回有限预览，变换生成完整文件，调用方负责登记、溯源与发布。"""

from __future__ import annotations

from typing import Any, Literal, NotRequired, TypedDict

from pydantic import BaseModel, Field

from ..config import AppPaths
from .preprocessing_worker import LocalPreprocessingWorkerRunner, PreprocessingWorkerRunner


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


class DataQueryTransformService:
    """只允许引用已绑定数据集作为外部数据源。SQL 规则和列映射由两种执行路径共享。"""

    def __init__(
        self,
        paths: AppPaths,
        *,
        worker_runner: PreprocessingWorkerRunner | None = None,
    ) -> None:
        self._paths = paths
        self._worker_runner = worker_runner or LocalPreprocessingWorkerRunner()

    def query(self, input_data: DataQueryInput) -> DataQueryResult:
        """在当前进程统计全部结果并返回预览。不会生成文件或登记数据集。"""
        from .dataset_sql_engine import DatasetSqlEngine

        return DatasetSqlEngine().query(input_data)

    def transform(self, input_data: DataTransformInput) -> DataTransformResult:
        """交给预处理工作进程，在临时目录生成新的 Parquet。源文件保持不变。"""
        return self._worker_runner.transform(input_data, self._paths)
