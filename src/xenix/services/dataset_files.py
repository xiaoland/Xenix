from __future__ import annotations

import codecs
import csv
import logging
import shutil
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

import polars as pl

from ..config import AppPaths
from ..exceptions import ValidationError
from .dataset_contracts import (
    ExportDatasetCopyInput,
    MaterializeManualApplyCsvInput,
)
from .dataset_inspection import (
    InspectDatasetInput,
    detect_source_format,
)
from .storage.models import (
    DatasetRow,
    DatasetSourceFormat,
)
from .tabular import (
    TabularRuntimeError,
    load_tabular_frame,
)

LOGGER = logging.getLogger("xenix.services.dataset")


def inspect_source[T](input_data: InspectDatasetInput, reader: Callable[[Path], T], operation: str) -> T:
    source_path = Path(input_data.source_path).expanduser()
    if not source_path.is_absolute():
        raise ValidationError("Dataset source path must be absolute.")
    if not source_path.exists() or not source_path.is_file():
        raise ValidationError("Dataset source path must point to an existing file.")
    try:
        return reader(source_path)
    except ValidationError:
        raise
    except Exception as exc:  # pragma: no cover - exercised by failure surface
        raise _dataset_read_failure(
            source_path=source_path,
            operation=operation,
            exc=exc,
            message="Unable to read dataset file.",
        ) from exc


def materialize_manual_apply_csv(paths: AppPaths, input_data: MaterializeManualApplyCsvInput) -> Path:
    feature_columns = [column.strip() for column in input_data.feature_columns if column.strip()]
    if not feature_columns:
        raise ValidationError("Manual apply requires at least one feature column.")
    if not input_data.rows:
        raise ValidationError("Manual apply requires at least one row.")

    normalized_rows: list[dict[str, str]] = []
    expected_columns = set(feature_columns)
    for row in input_data.rows:
        if set(row) != expected_columns:
            raise ValidationError("Manual apply rows must match the selected feature columns exactly.")
        normalized_rows.append(
            {column: "" if row.get(column) is None else str(row.get(column, "")) for column in feature_columns}
        )

    directory = paths.temp / "manual-apply"
    directory.mkdir(parents=True, exist_ok=True)
    csv_path = directory / f"{uuid4().hex}.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=feature_columns)
        writer.writeheader()
        writer.writerows(normalized_rows)
    return csv_path


def export_dataset_copy(get_dataset: Callable[[int], DatasetRow], input_data: ExportDatasetCopyInput) -> Path:
    destination_path = Path(input_data.destination_path).expanduser()
    if not destination_path.is_absolute():
        raise ValidationError("Export destination path must be absolute.")

    dataset = get_dataset(input_data.dataset_id)
    source_path = Path(dataset.source_path)
    if not source_path.exists() or not source_path.is_file():
        raise ValidationError("Dataset source file is missing.")

    destination_path.parent.mkdir(parents=True, exist_ok=True)
    destination_suffix = destination_path.suffix.lower()
    if destination_suffix not in {".csv", ".xlsx"}:
        raise ValidationError("Export destination must end with .csv or .xlsx.")

    source_format = _resolve_export_source_format(source_path, dataset.source_format)
    frame = _load_export_frame(source_path, source_format)
    temp_destination_path = _temporary_export_path(destination_path)
    try:
        if destination_suffix == ".csv":
            csv_encoding = _normalize_csv_encoding(input_data.csv_encoding)
            _write_export_csv(frame, temp_destination_path, csv_encoding)
        else:
            frame.write_excel(temp_destination_path)
        temp_destination_path.replace(destination_path)
    except Exception:
        temp_destination_path.unlink(missing_ok=True)
        raise
    return destination_path


def _resolve_export_source_format(source_path: Path, dataset_format: DatasetSourceFormat) -> DatasetSourceFormat:
    detected_format = detect_source_format(source_path)
    if detected_format is not DatasetSourceFormat.UNKNOWN:
        return detected_format
    if dataset_format is DatasetSourceFormat.UNKNOWN:
        raise ValidationError("Dataset source file format is not supported for export.")
    return dataset_format


def _load_export_frame(source_path: Path, source_format: DatasetSourceFormat) -> pl.DataFrame:
    try:
        return load_tabular_frame(source_path, source_format)
    except Exception as exc:  # pragma: no cover - exercised by failure surface
        raise _dataset_read_failure(
            source_path=source_path,
            operation="export_dataset_copy",
            exc=exc,
            message="Unable to read dataset file for export.",
        ) from exc


def _write_export_csv(frame: pl.DataFrame, destination_path: Path, csv_encoding: str) -> None:
    if csv_encoding == "utf-8":
        frame.write_csv(destination_path)
        return
    if csv_encoding == "utf-8-sig":
        frame.write_csv(destination_path, include_bom=True)
        return

    utf8_path = _temporary_export_path(destination_path)
    try:
        frame.write_csv(utf8_path)
        with utf8_path.open("r", encoding="utf-8", newline="") as source:
            with destination_path.open("w", encoding=csv_encoding, newline="") as target:
                shutil.copyfileobj(source, target)
    finally:
        utf8_path.unlink(missing_ok=True)


def _temporary_export_path(destination_path: Path) -> Path:
    return destination_path.with_name(f".{destination_path.stem}.{uuid4().hex}{destination_path.suffix}")


def _dataset_read_failure(
    *,
    source_path: Path,
    operation: str,
    exc: Exception,
    message: str,
) -> ValidationError:
    source_format = detect_source_format(source_path)
    LOGGER.exception("Dataset read failed during %s for %s.", operation, source_path)
    error_details: dict[str, object] = {
        "operation": operation,
        "source_path": str(source_path),
        "source_format": source_format.value,
        "exception_type": type(exc).__name__,
        "exception_message": str(exc),
    }
    repair_hints = [
        "Verify that the file is readable and matches its extension, then retry.",
    ]
    retryable = False
    if isinstance(exc, TabularRuntimeError):
        error_details["tabular"] = exc.error_details
        repair_hints = [
            "Close running Xenix or Python processes that may keep old binaries loaded, then repair the environment.",
            "Run `pdm sync -d --clean` from the project root so `polars` and `polars-runtime-*` are reinstalled to the same version.",
        ]
        message = "Unable to read dataset file because the Polars runtime is unavailable."
    return ValidationError(
        message,
        error_code="tabular_runtime_unavailable"
        if isinstance(exc, TabularRuntimeError)
        else "dataset_file_read_failed",
        error_details=error_details,
        repair_hints=repair_hints,
        retryable=retryable,
    )


def _normalize_csv_encoding(encoding_name: str) -> str:
    normalized = encoding_name.strip()
    if not normalized:
        raise ValidationError("CSV export encoding cannot be empty.")
    try:
        return codecs.lookup(normalized).name
    except LookupError as exc:
        raise ValidationError(f"CSV export encoding '{encoding_name}' is not supported.") from exc
