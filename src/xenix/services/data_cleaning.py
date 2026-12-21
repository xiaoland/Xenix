"""Public cleaning boundary: metadata and requests do not import the execution engine."""

from __future__ import annotations

from ..config import AppPaths
from .cleaning.catalog import OPERATIONS, CleaningMetadata, cleaning_operation_group_names, cleaning_operation_metadata
from .cleaning.contracts import CleanDatasetInput, CleanDatasetResult, CleanOperation
from .cleaning.reports import CleaningReport, OperationResult, ValidationResult
from .preprocessing_worker import LocalPreprocessingWorkerRunner, PreprocessingWorkerRunner


class DataCleaningService:
    def __init__(
        self,
        paths: AppPaths,
        *,
        worker_runner: PreprocessingWorkerRunner | None = None,
    ) -> None:
        self._paths = paths
        self._worker_runner = worker_runner or LocalPreprocessingWorkerRunner()

    def clean_dataset(self, input_data: CleanDatasetInput) -> CleanDatasetResult:
        """按 OPERATIONS 逐步应用于整表。失败不登记数据，空步骤复用源文件。"""
        return self._worker_runner.clean(input_data, self._paths)


__all__ = [
    "OPERATIONS",
    "CleanDatasetInput",
    "CleanDatasetResult",
    "CleanOperation",
    "CleaningReport",
    "DataCleaningService",
    "OperationResult",
    "ValidationResult",
    "cleaning_operation_group_names",
    "CleaningMetadata",
    "cleaning_operation_metadata",
]
