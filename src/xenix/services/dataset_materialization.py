"""Prepare one source at a time without holding a database write lock across file I/O."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path

import polars as pl
from sqlalchemy.orm import sessionmaker
from sqlmodel import Session

from ..config import AppPaths
from ..exceptions import ValidationError
from .dataset_contracts import RegisterDatasetInput, RegisteredDatasetAttachment, RegisteredDatasetAttachmentItem
from .dataset_inspection import detect_source_format
from .storage.identity import reserve_ids
from .storage.models import DatasetSourceFormat
from .tabular import TabularSchema, apply_tabular_schema, resolve_tabular_schema_for_loaded_frame


@dataclass(frozen=True)
class _SourceTable:
    frame: pl.DataFrame
    sheet_name: str | None
    sheet_index: int | None


@dataclass(frozen=True)
class PreparedTable:
    item: RegisteredDatasetAttachmentItem
    path: Path
    sheet_name: str | None
    sheet_index: int | None


@dataclass(frozen=True)
class PreparedSource:
    request: RegisterDatasetInput
    source_path: Path
    source_format: DatasetSourceFormat
    tables: list[PreparedTable]


class DatasetBatch:
    """Prepare files inside DatasetService.prepare_batch, releasing each file's frames before the next.

    Receipts are provisional until the transaction commits. Pass this batch to append_user_message
    to register with its message, or commit inside register_in for a standalone registration.
    """

    def __init__(
        self, sessions: sessionmaker[Session], paths: AppPaths, cleanup: ExitStack,
        register: Callable[[Session, PreparedSource], None],
    ) -> None:
        self._session_factory = sessions
        self._paths = paths
        self._cleanup = cleanup
        self._register = register
        self._sources: list[PreparedSource] = []

    @contextmanager
    def register_in(self, session: Session) -> Iterator[None]:
        """Add rows to the caller's transaction. The caller commits inside this block.

        A failed commit propagates to prepare_batch, which removes every provisional file.
        """
        for source in self._sources:
            self._register(session, source)
        yield
        self._cleanup.pop_all()

    def stage(self, input_data: RegisterDatasetInput) -> RegisteredDatasetAttachment:
        source_path = Path(input_data.source_path).expanduser()
        if not source_path.is_absolute():
            raise ValidationError("Dataset source path must be absolute.")
        if not source_path.exists() or not source_path.is_file():
            raise ValidationError("Dataset source path must point to an existing file.")

        source_format = detect_source_format(source_path)
        if source_format is DatasetSourceFormat.UNKNOWN:
            raise ValidationError("Only .csv, .parquet, .xlsx, and .xls dataset files are supported.")

        name = input_data.name.strip() if input_data.name else source_path.stem
        if not name:
            raise ValidationError("Dataset name cannot be empty.")

        tables = _load_import_frames(source_path, source_format)
        if not tables:
            raise ValidationError("Dataset file must contain at least one non-empty table.")

        dataset_numbers = reserve_ids(self._session_factory, len(tables))
        derived = input_data.derivation is not None or bool(input_data.derived_from_dataset_id)
        directory = self._paths.state / "datasets" / ("derived" if derived else "imported")
        directory.mkdir(parents=True, exist_ok=True)
        prepared = []
        for dataset_id, table in zip(dataset_numbers, tables, strict=True):
            output = directory / f"{dataset_id}.parquet"
            self._cleanup.callback(output.unlink, missing_ok=True)
            frame = table.frame
            frame.write_parquet(output)
            item = RegisteredDatasetAttachmentItem(
                dataset_id=dataset_id,
                name=f"{name} - {table.sheet_name}" if len(tables) > 1 and table.sheet_name else name,
                file_name=source_path.name,
                source_format=source_format.value,
                row_count=frame.height,
                column_count=frame.width,
                preview_columns=frame.columns,
            )
            prepared.append(PreparedTable(item, output, table.sheet_name, table.sheet_index))
        self._sources.append(PreparedSource(input_data, source_path, source_format, prepared))
        items = [table.item for table in prepared]
        return RegisteredDatasetAttachment(**items[0].model_dump(), datasets=items)


def _load_import_frames(
    source_path: Path,
    source_format: DatasetSourceFormat,
) -> list[_SourceTable]:
    if source_format is DatasetSourceFormat.CSV:
        frame = pl.read_csv(source_path, try_parse_dates=False, infer_schema_length=None)
        schema = resolve_tabular_schema_for_loaded_frame(source_path, source_format, frame)
        return [_source_table(frame, schema=schema, sheet_name=None, sheet_index=None)]
    if source_format is DatasetSourceFormat.PARQUET:
        frame = pl.read_parquet(source_path)
        schema = resolve_tabular_schema_for_loaded_frame(source_path, source_format, frame)
        return [_source_table(frame, schema=schema, sheet_name=None, sheet_index=None)]
    if source_format in {DatasetSourceFormat.XLSX, DatasetSourceFormat.XLS}:
        workbook = pl.read_excel(
            source_path,
            engine="calamine",
            sheet_id=0,
            raise_if_empty=False,
        )
        if isinstance(workbook, pl.DataFrame):
            schema = resolve_tabular_schema_for_loaded_frame(
                source_path,
                source_format,
                workbook,
                sheet_name=0,
            )
            return [_source_table(workbook, schema=schema, sheet_name=None, sheet_index=0)]
        specs: list[_SourceTable] = []
        for index, (sheet_name, frame) in enumerate(workbook.items()):
            if frame.width == 0:
                continue
            schema = resolve_tabular_schema_for_loaded_frame(
                source_path,
                source_format,
                frame,
                sheet_name=str(sheet_name),
            )
            specs.append(
                _source_table(
                    frame,
                    schema=schema,
                    sheet_name=str(sheet_name),
                    sheet_index=index,
                )
            )
        return specs
    raise ValidationError("Only .csv, .parquet, .xlsx, and .xls dataset files are supported.")


def _source_table(
    frame: pl.DataFrame,
    *,
    schema: TabularSchema,
    sheet_name: str | None,
    sheet_index: int | None,
) -> _SourceTable:
    if frame.width == 0:
        raise ValidationError("Dataset file must contain at least one column.")
    return _SourceTable(apply_tabular_schema(frame, schema), sheet_name, sheet_index)
