from __future__ import annotations

import importlib.metadata
import math
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd
import duckdb

from ..exceptions import ValidationError
from .storage.models import DatasetSourceFormat
from .tabular_schema import (
    TabularColumnSchema as TabularColumnSchema,
    TabularSchema as TabularSchema,
    reconcile_tabular_schema_to_loaded_columns as reconcile_tabular_schema_to_loaded_columns,
    resolve_tabular_column_index as resolve_tabular_column_index,
    resolve_tabular_schema as resolve_tabular_schema,
    tabular_schema_payload as tabular_schema_payload,
    tabular_schema_tool_names as tabular_schema_tool_names,
)


if TYPE_CHECKING:
    import polars as pl


class TabularRuntimeError(RuntimeError):
    def __init__(self, message: str, *, error_details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.error_details = dict(error_details or {})


@dataclass(frozen=True)
class LoadedPandasFrame:
    frame: pd.DataFrame
    schema: TabularSchema


def tabular_runtime_versions() -> dict[str, str]:
    versions: dict[str, str] = {}
    for package_name in ("polars", "polars-runtime-32", "polars-runtime-64", "fastexcel"):
        try:
            versions[package_name] = importlib.metadata.version(package_name)
        except importlib.metadata.PackageNotFoundError:
            continue
    return versions


def load_tabular_frame(path: Path, source_format: DatasetSourceFormat) -> pl.DataFrame:
    try:
        import polars as pl
    except Exception as exc:  # pragma: no cover - depends on local runtime state
        raise TabularRuntimeError(
            "Polars import failed.",
            error_details=_tabular_runtime_error_details(
                path=path,
                source_format=source_format,
                exc=exc,
                phase="import",
            ),
        ) from exc

    try:
        if source_format is DatasetSourceFormat.CSV:
            return pl.read_csv(path, try_parse_dates=False, infer_schema_length=None)
        if source_format is DatasetSourceFormat.PARQUET:
            return pl.read_parquet(path)
        if source_format in {DatasetSourceFormat.XLSX, DatasetSourceFormat.XLS}:
            return pl.read_excel(path, engine="calamine")
    except Exception as exc:  # pragma: no cover - depends on local runtime state
        raise TabularRuntimeError(
            "Polars failed to read the dataset file.",
            error_details=_tabular_runtime_error_details(
                path=path,
                source_format=source_format,
                exc=exc,
                phase="read",
            ),
        ) from exc

    raise ValidationError("Only .csv, .parquet, .xlsx, and .xls dataset files are supported.")


def load_pandas_frame_with_schema(
    path: Path,
    source_format: DatasetSourceFormat,
    *,
    preserve_types: bool = False,
) -> LoadedPandasFrame:
    """Load a pandas frame and project its columns into the shared schema.

    Spreadsheet reads default to the historical string-preserving tool shape.
    Type-sensitive local operations may opt into pandas' native dtype/NA
    inference with ``preserve_types=True`` without changing query behavior.
    """

    frame = _load_pandas_frame_for_tools(path, source_format, preserve_types=preserve_types)
    schema = resolve_tabular_schema(frame.columns)
    return LoadedPandasFrame(frame=apply_tabular_schema(frame, schema), schema=schema)


def load_tabular_schema(
    path: Path,
    source_format: DatasetSourceFormat,
    *,
    sheet_name: str | int | None = None,
) -> TabularSchema:
    """Resolve a file's schema through the authoritative pandas header route.

    The route reads headers only and is useful to consumers that need the
    source-column order without materializing all rows.  ``sheet_name`` may
    select a workbook sheet by name or zero-based index.  Loader-derived
    pandas suffixes are normalized by :func:`resolve_tabular_schema`, which
    also recognizes Polars/calamine suffixes when a Polars frame is supplied
    directly.
    """

    if source_format is DatasetSourceFormat.XLS:
        # The native tabular loader supports legacy BIFF workbooks through
        # Calamine, while pandas may not have an XLS engine installed.  Keep
        # the supported-loader boundary intact even though this fallback must
        # inspect the loaded frame rather than only its header.
        frame = load_tabular_frame(path, source_format)
        return resolve_tabular_schema(frame.columns)

    frame = _load_pandas_frame_for_tools(
        path,
        source_format,
        preserve_types=False,
        header_only=True,
        sheet_name=sheet_name,
    )
    return resolve_tabular_schema(frame.columns)


def resolve_tabular_schema_for_loaded_frame(
    path: Path,
    source_format: DatasetSourceFormat,
    frame: pd.DataFrame | pl.DataFrame,
    *,
    sheet_name: str | int | None = None,
) -> TabularSchema:
    """Return the canonical schema that can safely be applied to ``frame``.

    A header-only schema preserves pandas' stable treatment of spreadsheet
    headers, including numeric cells.  Some malformed workbooks, however,
    have trailing blank header cells which pandas omits while Calamine still
    exposes as data columns.  The loaded frame is then the authority for the
    visible width; its extra positions receive the same canonical treatment
    as loader placeholders.  Legacy ``.xls`` files use the already-loaded
    frame directly so supported Calamine reads do not depend on pandas/XLRD.
    """

    if not hasattr(frame, "columns"):
        raise TypeError("resolve_tabular_schema_for_loaded_frame expects a tabular frame.")
    loaded_columns = list(frame.columns)
    if source_format is DatasetSourceFormat.XLS:
        return resolve_tabular_schema(loaded_columns)
    header_schema = load_tabular_schema(path, source_format, sheet_name=sheet_name)
    return reconcile_tabular_schema_to_loaded_columns(header_schema, loaded_columns)


def apply_tabular_schema[Frame: (pd.DataFrame, pl.DataFrame)](frame: Frame, schema: TabularSchema) -> Frame:
    """Apply canonical names by position, preserving duplicate loader columns safely.

    A mapping-based rename is intentionally not used here: loaders may expose
    duplicate labels, in which case a dict can collapse multiple source
    columns before the canonical schema is applied.  The schema's ordered
    columns are the authority for the output labels.  Pandas uses ``set_axis``;
    Polars uses its positional ``columns`` setter on a cloned frame.
    """

    if isinstance(frame, pd.DataFrame):
        _validate_tabular_schema_shape(frame, schema)
        return frame.set_axis(tabular_schema_tool_names(schema), axis="columns")
    if frame.__class__.__module__.startswith("polars"):
        return apply_tabular_schema_to_polars(frame, schema)
    raise TypeError("apply_tabular_schema expects a pandas or Polars DataFrame.")


def apply_tabular_schema_to_polars(frame: pl.DataFrame, names_or_schema: list[str] | TabularSchema) -> pl.DataFrame:
    """Apply canonical names to a Polars DataFrame by position.

    Polars' ``columns`` setter is positional and therefore remains safe when
    the loader supplied duplicate labels.  A clone keeps this utility's
    projection semantics aligned with pandas ``set_axis`` (the input is not
    mutated).  The helper intentionally avoids importing Polars at module
    import time.
    """

    if not frame.__class__.__module__.startswith("polars"):
        raise TypeError("apply_tabular_schema_to_polars expects a Polars DataFrame.")
    if isinstance(names_or_schema, TabularSchema):
        _validate_tabular_schema_shape(frame, names_or_schema)
        names = tabular_schema_tool_names(names_or_schema)
    else:
        names = list(names_or_schema)
        if len(frame.columns) != len(names):
            raise ValidationError("Tabular schema column count does not match the Polars frame column count.")
    clone = frame.clone()
    clone.columns = names
    return clone


def _validate_tabular_schema_shape(frame: pd.DataFrame | pl.DataFrame, schema: TabularSchema) -> None:
    if len(frame.columns) != len(schema.columns):
        raise ValidationError("Tabular schema column count does not match the frame column count.")
    expected_indexes = list(range(len(schema.columns)))
    actual_indexes = [column.index for column in schema.columns]
    if actual_indexes != expected_indexes:
        raise ValidationError("Tabular schema column indexes must be strict zero-based positions.")


def preview_rows(frame: pl.DataFrame, *, limit: int) -> list[list[str]]:
    return [
        [format_value(value) for value in row]
        for row in frame.head(limit).iter_rows()
    ]


def format_value(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    return str(value)


def _load_pandas_frame_for_tools(
    path: Path,
    source_format: DatasetSourceFormat,
    *,
    preserve_types: bool = False,
    header_only: bool = False,
    sheet_name: str | int | None = None,
) -> pd.DataFrame:
    if source_format is DatasetSourceFormat.CSV:
        return pd.read_csv(path, nrows=0) if header_only else pd.read_csv(path)
    if source_format is DatasetSourceFormat.PARQUET:
        query = "SELECT * FROM read_parquet(?) LIMIT 0" if header_only else "SELECT * FROM read_parquet(?)"
        return duckdb.connect(database=":memory:").execute(
            query,
            [str(path)],
        ).fetchdf()
    if source_format in {DatasetSourceFormat.XLSX, DatasetSourceFormat.XLS}:
        read_options: dict[str, Any] = {"nrows": 0} if header_only else {}
        if sheet_name is not None:
            read_options["sheet_name"] = sheet_name
        if preserve_types:
            return pd.read_excel(path, **read_options)
        return pd.read_excel(path, dtype=str, keep_default_na=False, **read_options)
    raise ValidationError("Only .csv, .parquet, .xlsx, and .xls dataset files are supported.")


def _tabular_runtime_error_details(
    *,
    path: Path,
    source_format: DatasetSourceFormat,
    exc: Exception,
    phase: str,
) -> dict[str, Any]:
    return {
        "engine": "polars",
        "phase": phase,
        "source_path": str(path),
        "source_format": source_format.value,
        "exception_type": type(exc).__name__,
        "exception_message": str(exc),
        "package_versions": tabular_runtime_versions(),
    }
