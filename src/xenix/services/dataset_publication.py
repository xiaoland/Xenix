"""Publish derived tables and their user-openable exports as one domain operation."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from ..config import AppPaths
from ..exceptions import ValidationError, report_exception
from .artifact_service import ArtifactService
from .dataset_contracts import DatasetDerivationInput, PublishDatasetInput, PublishedDataset, RegisterDatasetInput
from .dataset_export_service import DatasetExportService
from .dataset_inspection import InspectDatasetInput, detect_source_format, load_dataframe
from .dataset_service import DatasetService
from .storage import StorageBootstrapService


def integrate_datasets(paths: AppPaths, datasets: DatasetService, source: DatasetDerivationInput) -> Path:
    """按声明顺序纵向合并，保留重复输入。每次整合独占文件，同名并发请求不会覆盖彼此。"""
    import pandas as pd  # type: ignore[import-untyped]

    frames = []
    for item in source.inputs:
        path = Path(datasets.get_dataset(item.dataset_id).source_path).expanduser().resolve()
        source_format = detect_source_format(path)
        if source_format.value == "unknown":
            raise ValidationError("Only .csv, .parquet, .xlsx, and .xls dataset files are supported.")
        frames.append(load_dataframe(path, source_format))
    directory = paths.artifacts / "datasets" / "integrated"
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"{uuid4().hex}.csv"
    pd.concat(frames, ignore_index=True).to_csv(destination, index=False)
    return destination


def publish_dataset(request: PublishDatasetInput, paths: AppPaths) -> PublishedDataset:
    """在执行进程内检查、登记并发布工作簿。导出失败时回收尚无引用的登记，保留原始异常。"""
    source = request.output_path.expanduser()
    if not source.is_absolute():
        raise ValidationError("Generated dataset output path must be absolute.")
    source_path = str(source.resolve())
    context = StorageBootstrapService().initialize(paths)
    try:
        datasets = DatasetService(context.session_factory, paths)
        exports = DatasetExportService(
            paths=paths, dataset_service=datasets, artifact_service=ArtifactService(context.session_factory),
        )
        inspection = datasets.inspect_source_file(InspectDatasetInput(source_path=source_path))
        dataset = datasets.register_dataset(RegisterDatasetInput(
            source_path=source_path, name=request.name, derived_from_dataset_id=request.derived_from_dataset_id,
            derivation=request.derivation,
        ))
        try:
            artifact = exports.materialize_dataset_export_artifact(dataset.id, metadata_payload=request.metadata_payload)
        except Exception:
            try:
                datasets.discard_unreferenced_dataset(dataset.id)
            except Exception as cleanup_error:
                report_exception(cleanup_error)
            raise
        return PublishedDataset(
            dataset_id=dataset.id, artifact_id=artifact.artifact_id, summary=request.summary,
            inspection=inspection.model_dump(mode="json", exclude={"source_path"}),
        )
    finally:
        context.engine.dispose()
