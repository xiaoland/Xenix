"""数据集 SQL 入口。查询返回有限预览，变换生成完整文件，调用方负责登记、溯源与发布。"""

from __future__ import annotations

from ..config import AppPaths
from .dataset_sql_contracts import (
    ColumnReferenceMode,
    DataQueryInput,
    DataQueryResult,
    DataTransformInput,
    DataTransformResult,
    DatasetSqlBinding,
    DatasetSqlInput,
    SqlColumn,
    SqlValidation,
    TransformReport,
    TransformSource,
)
from .preprocessing_worker import LocalPreprocessingWorkerRunner, PreprocessingWorkerRunner


__all__ = [
    "ColumnReferenceMode",
    "DataQueryInput",
    "DataQueryResult",
    "DataQueryTransformService",
    "DataTransformInput",
    "DataTransformResult",
    "DatasetSqlBinding",
    "DatasetSqlInput",
    "SqlColumn",
    "SqlValidation",
    "TransformReport",
    "TransformSource",
]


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
