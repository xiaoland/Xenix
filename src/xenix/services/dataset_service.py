from __future__ import annotations

import codecs
import csv
import logging
import shutil
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import polars as pl
from sqlalchemy.orm import sessionmaker
from sqlmodel import Session

from ..config import AppPaths
from ..exceptions import NotFoundError, ValidationError, report_exception
from .dataset_contracts import (
    DatasetAttachmentInput as DatasetAttachmentInput,
    DatasetAuditInputPresentation as DatasetAuditInputPresentation,
    DatasetAuditPresentation as DatasetAuditPresentation,
    DatasetDerivationInput as DatasetDerivationInput,
    DatasetDerivationSourceInput as DatasetDerivationSourceInput,
    DatasetSourcePresentation as DatasetSourcePresentation,
    ExportDatasetCopyInput as ExportDatasetCopyInput,
    MaterializeManualApplyCsvInput as MaterializeManualApplyCsvInput,
    RegisterDatasetInput as RegisterDatasetInput,
    RegisteredDatasetAttachment as RegisteredDatasetAttachment,
    RegisteredDatasetAttachmentItem as RegisteredDatasetAttachmentItem,
    RegisteredDatasetSummary as RegisteredDatasetSummary,
    RenameDatasetInput as RenameDatasetInput,
)
from .dataset_inspection import (
    DatasetAttachmentMetadata,
    DatasetInspection,
    InspectDatasetInput,
    detect_source_format,
    inspect_attachment_metadata_file,
    inspect_dataset_file,
)
from .storage.identity import reserve_ids
from .storage.models import (
    DatasetDerivationInputRow,
    DatasetDerivationRow,
    DatasetImportRow,
    DatasetRow,
    DatasetSourceFormat,
    DatasetWorkbookRow,
)
from .storage.repositories import DatasetRepository, MLTaskRepository, ProjectRepository
from .tabular import (
    TabularRuntimeError,
    TabularSchema,
    apply_tabular_schema,
    load_tabular_frame,
    resolve_tabular_schema_for_loaded_frame,
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


LOGGER = logging.getLogger("xenix.services.dataset")


@dataclass(frozen=True)
class _MaterializedDataset:
    row: DatasetRow
    original_file_name: str
    original_source_format: DatasetSourceFormat
    row_count: int
    column_count: int
    preview_columns: list[str]


@dataclass(frozen=True)
class _SourceTable:
    frame: pl.DataFrame
    sheet_name: str | None
    sheet_index: int | None


@dataclass(frozen=True)
class _DatasetOrigin:
    project_id: int
    derived: bool
    parent_id: int | None = None
    import_id: int | None = None
    workbook_id: int | None = None


class DatasetService:
    """登记时按工作表生成托管副本并一次提交，预览和对话附件从同一副本读取。"""

    def __init__(self, session_factory: sessionmaker[Session], paths: AppPaths) -> None:
        self._session_factory = session_factory
        self._paths = paths
        self._projects = ProjectRepository()
        self._datasets = DatasetRepository()

    def register_dataset(self, input_data: RegisterDatasetInput) -> DatasetRow:
        """Register a source file by materializing an app-owned Parquet copy.

        The returned DatasetRow's source_path and source_format describe the
        app-owned Parquet copy, not the caller's original file; the original
        provenance is preserved on the paired DatasetImportRow.
        """
        return self._register_materialized_datasets(input_data)[0].row

    def _register_materialized_datasets(self, input_data: RegisterDatasetInput) -> list[_MaterializedDataset]:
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

        tables = self._load_import_frames(source_path, source_format)
        if not tables:
            raise ValidationError("Dataset file must contain at least one non-empty table.")

        dataset_numbers = reserve_ids(self._session_factory, len(tables))
        with self._session_factory() as session:
            now = _utc_now()
            origin = self._register_origin(session, input_data, source_path, source_format, tables, now)
            materialized: list[_MaterializedDataset] = []
            written_paths: list[Path] = []
            try:
                for dataset_id, table in zip(dataset_numbers, tables, strict=True):
                    multi_sheet = len(tables) > 1 and table.sheet_name
                    dataset_name = f"{name} - {table.sheet_name}" if multi_sheet else name
                    output_path = self._dataset_storage_path(dataset_id, derived=origin.derived)
                    frame = table.frame
                    frame.write_parquet(output_path)
                    written_paths.append(output_path)
                    row = DatasetRow(
                        id=dataset_id,
                        project_id=origin.project_id,
                        name=dataset_name,
                        source_path=str(output_path),
                        source_format=DatasetSourceFormat.PARQUET,
                        import_id=origin.import_id,
                        workbook_id=origin.workbook_id,
                        sheet_name=table.sheet_name,
                        sheet_index=table.sheet_index,
                        derived_from_dataset_id=origin.parent_id,
                        ml_task_id=None,
                        created_at=now,
                        updated_at=now,
                    )
                    self._datasets.create(session, row)
                    if input_data.derivation is not None:
                        self._create_dataset_derivation(
                            session,
                            dataset_id=row.id,
                            derivation=input_data.derivation,
                            now=now,
                        )
                    materialized.append(
                        _MaterializedDataset(
                            row=row,
                            original_file_name=source_path.name,
                            original_source_format=source_format,
                            row_count=int(frame.height),
                            column_count=int(frame.width),
                            preview_columns=[str(column) for column in frame.columns],
                        )
                    )
                session.commit()
            except Exception:
                session.rollback()
                for path in written_paths:
                    path.unlink(missing_ok=True)
                raise
            return materialized

    def _register_origin(
        self,
        session: Session,
        input_data: RegisterDatasetInput,
        source_path: Path,
        source_format: DatasetSourceFormat,
        tables: list[_SourceTable],
        now: datetime,
    ) -> _DatasetOrigin:
        derivation = input_data.derivation
        derivation_sources = self._resolve_derivation_sources(session, derivation)
        derived_from: DatasetRow | None = None
        if input_data.derived_from_dataset_id:
            derived_from = self._datasets.get(session, input_data.derived_from_dataset_id)
            if derived_from is None:
                raise NotFoundError(
                    f"Dataset '{input_data.derived_from_dataset_id}' was not found."
                )
            if derivation is not None and derived_from.id not in {
                source.id for source in derivation_sources
            }:
                raise ValidationError(
                    "The compatibility parent must be one of the derivation inputs."
                )
        elif derivation_sources:
            unique_source_ids = {source.id for source in derivation_sources}
            if len(unique_source_ids) == 1:
                derived_from = derivation_sources[0]
        source_datasets = derivation_sources or ([derived_from] if derived_from else [])
        project_id = self._resolve_project_id(
            session,
            input_data.project_id,
            source_datasets=source_datasets,
        )
        if source_datasets:
            return _DatasetOrigin(project_id, derived=True, parent_id=derived_from.id if derived_from else None)

        workbook_row: DatasetWorkbookRow | None = None
        import_row = self._datasets.create_import(
            session,
            DatasetImportRow(
                project_id=project_id,
                original_path=str(source_path.resolve()),
                original_file_name=source_path.name,
                source_format=source_format,
                status="succeeded",
                created_at=now,
            ),
        )
        if source_format in {DatasetSourceFormat.XLSX, DatasetSourceFormat.XLS}:
            workbook_row = self._datasets.create_workbook(
                session,
                DatasetWorkbookRow(
                    import_id=import_row.id,
                    sheet_count=len(tables),
                    engine="polars-calamine",
                    metadata_payload={
                        "sheet_names": [str(table.sheet_name) for table in tables],
                    },
                    created_at=now,
                ),
            )
        return _DatasetOrigin(
            project_id=project_id,
            derived=False,
            import_id=import_row.id,
            workbook_id=workbook_row.id if workbook_row else None,
        )

    def inspect_source_file(self, input_data: InspectDatasetInput) -> DatasetInspection:
        source_path = Path(input_data.source_path).expanduser()
        if not source_path.is_absolute():
            raise ValidationError("Dataset source path must be absolute.")
        if not source_path.exists() or not source_path.is_file():
            raise ValidationError("Dataset source path must point to an existing file.")
        try:
            return inspect_dataset_file(source_path)
        except ValidationError:
            raise
        except Exception as exc:  # pragma: no cover - exercised by failure surface
            raise self._dataset_read_failure(
                source_path=source_path,
                operation="inspect_source_file",
                exc=exc,
                message="Unable to read dataset file.",
            ) from exc

    def inspect_attachment_metadata(self, input_data: InspectDatasetInput) -> DatasetAttachmentMetadata:
        source_path = Path(input_data.source_path).expanduser()
        if not source_path.is_absolute():
            raise ValidationError("Dataset source path must be absolute.")
        if not source_path.exists() or not source_path.is_file():
            raise ValidationError("Dataset source path must point to an existing file.")
        try:
            return inspect_attachment_metadata_file(source_path)
        except ValidationError:
            raise
        except Exception as exc:  # pragma: no cover - exercised by failure surface
            raise self._dataset_read_failure(
                source_path=source_path,
                operation="inspect_attachment_metadata",
                exc=exc,
                message="Unable to read dataset file.",
            ) from exc

    def register_dataset_attachment(self, input_data: RegisterDatasetInput) -> RegisteredDatasetAttachment:
        materialized = self._register_materialized_datasets(input_data)
        items = [
            RegisteredDatasetAttachmentItem(
                dataset_id=item.row.id,
                name=item.row.name,
                file_name=item.original_file_name,
                source_format=item.original_source_format.value,
                row_count=item.row_count,
                column_count=item.column_count,
                preview_columns=item.preview_columns,
            )
            for item in materialized
        ]
        return RegisteredDatasetAttachment(**items[0].model_dump(), datasets=items)

    def discard_unreferenced_dataset(self, dataset_id: int) -> bool:
        normalized = dataset_id
        if not normalized:
            raise ValidationError("Dataset id cannot be empty.")
        with self._session_factory() as session:
            row = self._datasets.get(session, normalized)
            if row is None:
                return False
            if not self._is_discardable_dataset(row):
                raise ValidationError("Dataset is already owned by another workflow and cannot be discarded.")
            if self._has_dataset_references(session, row.id):
                raise ValidationError("Dataset is already referenced and cannot be discarded.")
            source_path = Path(row.source_path)
            self._delete_dataset_derivation(session, row.id)
            self._datasets.delete(session, row)
            session.commit()
            if self._is_service_owned_dataset_path(source_path):
                source_path.unlink(missing_ok=True)
            return True

    def rename_dataset(self, input_data: RenameDatasetInput) -> DatasetRow:
        new_name = input_data.new_name.strip()
        if not new_name:
            raise ValidationError("Dataset name cannot be empty.")

        with self._session_factory() as session:
            row = self._datasets.rename(session, input_data.dataset_id, new_name, _utc_now())
            if row is None:
                raise NotFoundError(f"Dataset '{input_data.dataset_id}' was not found.")
            session.commit()
            return row

    def list_datasets(self, project_id: int | None = None) -> list[DatasetRow]:
        with self._session_factory() as session:
            if project_id is None:
                return self._datasets.list_all(session)
            return self._datasets.list_by_project(session, project_id)

    def list_source_datasets(self, project_id: int | None = None) -> list[DatasetRow]:
        with self._session_factory() as session:
            if project_id is None:
                return self._datasets.list_sources(session)
            return self._datasets.list_source_by_project(session, project_id)

    def list_generated_datasets(self, project_id: int | None = None) -> list[DatasetRow]:
        with self._session_factory() as session:
            if project_id is None:
                return self._datasets.list_generated(session)
            return self._datasets.list_generated_by_project(session, project_id)

    def list_derived_datasets(self, source_dataset_id: int) -> list[DatasetRow]:
        with self._session_factory() as session:
            if self._datasets.get(session, source_dataset_id) is None:
                raise NotFoundError(f"Dataset '{source_dataset_id}' was not found.")
            return self._datasets.list_derived_by_source(session, source_dataset_id)

    def get_dataset(self, dataset_id: int) -> DatasetRow:
        with self._session_factory() as session:
            row = self._datasets.get(session, dataset_id)
            if row is None:
                raise NotFoundError(f"Dataset '{dataset_id}' was not found.")
            return row

    def list_workspace_datasets(self, project_id: int) -> list[RegisteredDatasetSummary]:
        return [RegisteredDatasetSummary.from_row(row) for row in self.list_datasets(project_id)]

    def registered_dataset_summary(self, dataset_id: int) -> RegisteredDatasetSummary:
        return RegisteredDatasetSummary.from_row(self.get_dataset(dataset_id))

    def preview_dataset(self, dataset_id: int) -> pl.DataFrame:
        return self._scan_registered_dataset(self.get_dataset(dataset_id)).head(25).collect()

    def dataset_attachment(self, dataset_id: int) -> DatasetAttachmentInput:
        """复用已登记的数据，只读取名称和尺寸，无需再次导入原文件。"""
        dataset = self.get_dataset(dataset_id)
        frame = self._scan_registered_dataset(dataset)
        return DatasetAttachmentInput(
            dataset_id=dataset.id,
            name=dataset.name,
            row_count=int(frame.select(pl.len()).collect().item()),
            column_count=len(frame.collect_schema()),
        )

    @staticmethod
    def _scan_registered_dataset(dataset: DatasetRow) -> pl.LazyFrame:
        path = Path(dataset.source_path)
        if not path.is_file():
            raise NotFoundError(f"Dataset '{dataset.name}' is unavailable.")
        if path.suffix.lower() == ".csv":
            return pl.scan_csv(path)
        return pl.scan_parquet(path)

    def get_dataset_audit(self, dataset_id: int) -> DatasetAuditPresentation | None:
        """Return persisted derivation evidence for one Dataset, if it has any."""

        with self._session_factory() as session:
            dataset = self._datasets.get(session, dataset_id)
            if dataset is None:
                raise NotFoundError(f"Dataset '{dataset_id}' was not found.")
            derivation = self._datasets.get_derivation(session, dataset.id)
            if derivation is None:
                return None
            return self._dataset_audit_presentation(session, dataset, derivation)

    def resolve_dataset_audits_for_tool_call(
        self,
        tool_call_message_id: int,
    ) -> list[DatasetAuditPresentation]:
        """Resolve generated Dataset evidence by its originating ToolCall."""

        if not tool_call_message_id:
            return []
        return self.resolve_dataset_audits_for_tool_calls([tool_call_message_id])

    def resolve_session_dataset_audits(
        self,
        *,
        dataset_ids: Collection[int],
        tool_call_message_ids: Collection[int],
        ml_task_ids: Collection[int],
    ) -> list[DatasetAuditPresentation]:
        """List attached and produced datasets using persisted provenance only."""
        with self._session_factory() as session:
            ids = set(dataset_ids)
            ids.update(row.dataset_id for row in self._datasets.list_derivations_by_tool_calls(
                session, tool_call_message_ids,
            ))
            ids.update(row.id for row in self._datasets.list_by_ml_tasks(session, ml_task_ids))
            audits = []
            for dataset_id in ids:
                dataset = self._datasets.get(session, dataset_id)
                if dataset is None:
                    raise NotFoundError(f"Dataset '{dataset_id}' was not found.")
                audits.append(self._dataset_audit_presentation(
                    session, dataset, self._datasets.get_derivation(session, dataset_id),
                ))
            return sorted(audits, key=lambda audit: (audit.created_at, audit.dataset_id))

    def resolve_dataset_audits_for_tool_calls(
        self,
        tool_call_message_ids: Collection[int],
    ) -> list[DatasetAuditPresentation]:
        """Resolve generated Dataset evidence for a set of originating ToolCalls."""

        requested = {
            message_id
            for message_id in tool_call_message_ids
            if isinstance(message_id, int) and message_id
        }
        if not requested:
            return []
        with self._session_factory() as session:
            audits: list[DatasetAuditPresentation] = []
            for derivation in self._datasets.list_derivations_by_tool_calls(session, requested):
                dataset = self._datasets.get(session, derivation.dataset_id)
                if dataset is not None:
                    audits.append(
                        self._dataset_audit_presentation(session, dataset, derivation)
                    )
            return audits

    def resolve_dataset_source_presentation(
        self,
        dataset_id: int,
    ) -> DatasetSourcePresentation | None:
        """Resolve bounded source metadata for a dataset without reading data.

        This is deliberately a soft read: deleted datasets/imports, legacy
        rows without import provenance, malformed identifiers and unavailable
        original files simply produce ``None`` or an unopenable presentation.
        In particular, the app-owned Parquet path on ``DatasetRow`` is never
        substituted for the original user-selected source file.
        """

        if not isinstance(dataset_id, int):
            return None
        normalized_id = dataset_id
        if not normalized_id:
            return None

        try:
            with self._session_factory() as session:
                dataset = self._datasets.get(session, normalized_id)
                if dataset is None:
                    return None

                import_id = dataset.import_id
                if import_id is None:
                    return None
                imported = self._datasets.get_import(session, import_id)
                if imported is None:
                    return None

                file_name = imported.original_file_name
                if not isinstance(file_name, str):
                    return None
                file_name = file_name.strip()
                if not file_name:
                    return None

                original_path = imported.original_path
                open_path: str | None = None
                local_path: str | None = None
                is_openable = False
                if isinstance(original_path, str):
                    original_path = original_path.strip()
                    if original_path:
                        try:
                            candidate = Path(original_path)
                            if candidate.is_absolute():
                                local_path = str(candidate)
                                if candidate.is_file():
                                    open_path = local_path
                                    is_openable = True
                        except (OSError, ValueError, RuntimeError):
                            # A stale or malformed path is a projection-level
                            # availability issue, not a thread-load failure.
                            pass

                return DatasetSourcePresentation(
                    dataset_id=normalized_id,
                    source_group_id=import_id,
                    file_name=file_name,
                    open_path=open_path,
                    is_openable=is_openable,
                    original_path=local_path,
                )
        except Exception as exc:
            report_exception(exc)
            # Historical/partially migrated storage must not make a Thread
            # unreadable merely because source enrichment failed.
            LOGGER.debug(
                "Unable to resolve source presentation for dataset %s.",
                normalized_id,
                exc_info=True,
            )
            return None

    def get_dataset_by_ml_task(self, ml_task_id: int) -> DatasetRow | None:
        with self._session_factory() as session:
            return self._datasets.get_by_ml_task(session, ml_task_id)

    def materialize_manual_apply_csv(self, input_data: MaterializeManualApplyCsvInput) -> Path:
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
                {
                    column: "" if row.get(column) is None else str(row.get(column, ""))
                    for column in feature_columns
                }
            )

        directory = self._paths.temp / "manual-apply"
        directory.mkdir(parents=True, exist_ok=True)
        csv_path = directory / f"{uuid4().hex}.csv"
        with csv_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=feature_columns)
            writer.writeheader()
            writer.writerows(normalized_rows)
        return csv_path

    def export_dataset_copy(self, input_data: ExportDatasetCopyInput) -> Path:
        destination_path = Path(input_data.destination_path).expanduser()
        if not destination_path.is_absolute():
            raise ValidationError("Export destination path must be absolute.")

        dataset = self.get_dataset(input_data.dataset_id)
        source_path = Path(dataset.source_path)
        if not source_path.exists() or not source_path.is_file():
            raise ValidationError("Dataset source file is missing.")

        destination_path.parent.mkdir(parents=True, exist_ok=True)
        destination_suffix = destination_path.suffix.lower()
        if destination_suffix not in {".csv", ".xlsx"}:
            raise ValidationError("Export destination must end with .csv or .xlsx.")

        source_format = self._resolve_export_source_format(source_path, dataset.source_format)
        frame = self._load_export_frame(source_path, source_format)
        temp_destination_path = self._temporary_export_path(destination_path)
        try:
            if destination_suffix == ".csv":
                csv_encoding = self._normalize_csv_encoding(input_data.csv_encoding)
                self._write_export_csv(frame, temp_destination_path, csv_encoding)
            else:
                frame.write_excel(temp_destination_path)
            temp_destination_path.replace(destination_path)
        except Exception:
            temp_destination_path.unlink(missing_ok=True)
            raise
        return destination_path

    def _resolve_export_source_format(self, source_path: Path, dataset_format: DatasetSourceFormat) -> DatasetSourceFormat:
        detected_format = detect_source_format(source_path)
        if detected_format is not DatasetSourceFormat.UNKNOWN:
            return detected_format
        if dataset_format is DatasetSourceFormat.UNKNOWN:
            raise ValidationError("Dataset source file format is not supported for export.")
        return dataset_format

    def _load_export_frame(self, source_path: Path, source_format: DatasetSourceFormat) -> pl.DataFrame:
        try:
            return load_tabular_frame(source_path, source_format)
        except Exception as exc:  # pragma: no cover - exercised by failure surface
            raise self._dataset_read_failure(
                source_path=source_path,
                operation="export_dataset_copy",
                exc=exc,
                message="Unable to read dataset file for export.",
            ) from exc

    def _write_export_csv(self, frame: pl.DataFrame, destination_path: Path, csv_encoding: str) -> None:
        if csv_encoding == "utf-8":
            frame.write_csv(destination_path)
            return
        if csv_encoding == "utf-8-sig":
            frame.write_csv(destination_path, include_bom=True)
            return

        utf8_path = self._temporary_export_path(destination_path)
        try:
            frame.write_csv(utf8_path)
            with utf8_path.open("r", encoding="utf-8", newline="") as source:
                with destination_path.open("w", encoding=csv_encoding, newline="") as target:
                    shutil.copyfileobj(source, target)
        finally:
            utf8_path.unlink(missing_ok=True)

    def _temporary_export_path(self, destination_path: Path) -> Path:
        return destination_path.with_name(
            f".{destination_path.stem}.{uuid4().hex}{destination_path.suffix}"
        )

    def _dataset_read_failure(
        self,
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
            error_code="tabular_runtime_unavailable" if isinstance(exc, TabularRuntimeError) else "dataset_file_read_failed",
            error_details=error_details,
            repair_hints=repair_hints,
            retryable=retryable,
        )

    def _normalize_csv_encoding(self, encoding_name: str) -> str:
        normalized = encoding_name.strip()
        if not normalized:
            raise ValidationError("CSV export encoding cannot be empty.")
        try:
            return codecs.lookup(normalized).name
        except LookupError as exc:
            raise ValidationError(f"CSV export encoding '{encoding_name}' is not supported.") from exc

    def _load_import_frames(
        self,
        source_path: Path,
        source_format: DatasetSourceFormat,
    ) -> list[_SourceTable]:
        if source_format is DatasetSourceFormat.CSV:
            frame = pl.read_csv(source_path, try_parse_dates=False, infer_schema_length=None)
            schema = resolve_tabular_schema_for_loaded_frame(source_path, source_format, frame)
            return [self._source_table(frame, schema=schema, sheet_name=None, sheet_index=None)]
        if source_format is DatasetSourceFormat.PARQUET:
            frame = pl.read_parquet(source_path)
            schema = resolve_tabular_schema_for_loaded_frame(source_path, source_format, frame)
            return [self._source_table(frame, schema=schema, sheet_name=None, sheet_index=None)]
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
                return [self._source_table(workbook, schema=schema, sheet_name=None, sheet_index=0)]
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
                    self._source_table(
                        frame,
                        schema=schema,
                        sheet_name=str(sheet_name),
                        sheet_index=index,
                    )
                )
            return specs
        raise ValidationError("Only .csv, .parquet, .xlsx, and .xls dataset files are supported.")

    def _source_table(
        self,
        frame: pl.DataFrame,
        *,
        schema: TabularSchema,
        sheet_name: str | None,
        sheet_index: int | None,
    ) -> _SourceTable:
        if frame.width == 0:
            raise ValidationError("Dataset file must contain at least one column.")
        return _SourceTable(apply_tabular_schema(frame, schema), sheet_name, sheet_index)

    def _dataset_storage_path(self, dataset_id: int, *, derived: bool) -> Path:
        directory = self._paths.state / "datasets" / ("derived" if derived else "imported")
        directory.mkdir(parents=True, exist_ok=True)
        return directory / f"{dataset_id}.parquet"

    def _dataset_audit_presentation(
        self,
        session: Session,
        dataset: DatasetRow,
        derivation: DatasetDerivationRow | None,
    ) -> DatasetAuditPresentation:
        if derivation is None:
            task = MLTaskRepository().get(session, dataset.ml_task_id) if dataset.ml_task_id else None
            source_ids = list((task.result_payload or {}).get("source_dataset_ids", [])) if task else []
            if not source_ids and dataset.derived_from_dataset_id:
                source_ids = [dataset.derived_from_dataset_id]
            legacy_inputs: list[DatasetAuditInputPresentation] = []
            for position, source_id in enumerate(source_ids):
                source = self._datasets.get(session, source_id)
                legacy_inputs.append(DatasetAuditInputPresentation(
                    dataset_id=source_id, name=source.name if source else str(source_id), position=position,
                ))
            return DatasetAuditPresentation(
                dataset_id=dataset.id, name=dataset.name,
                generation=self._dataset_generation(session, dataset.id, {}),
                operation_name=f"model.{task.task_type.value}" if task else (
                    "derived" if legacy_inputs else "import"
                ),
                parameters_payload={"ml_task_id": task.id} if task else {},
                created_at=dataset.created_at, inputs=legacy_inputs,
            )
        input_rows = self._datasets.list_derivation_inputs(session, dataset.id)
        inputs: list[DatasetAuditInputPresentation] = []
        for edge in input_rows:
            source = self._datasets.get(session, edge.input_dataset_id)
            inputs.append(
                DatasetAuditInputPresentation(
                    dataset_id=edge.input_dataset_id,
                    name=source.name if source is not None else str(edge.input_dataset_id),
                    position=edge.input_position,
                    alias=edge.alias,
                )
            )
        return DatasetAuditPresentation(
            dataset_id=dataset.id,
            name=dataset.name,
            generation=self._dataset_generation(session, dataset.id, {}),
            operation_name=derivation.operation_name,
            parameters_payload=dict(derivation.parameters_payload),
            agent_explanation=derivation.agent_explanation,
            tool_call_message_id=derivation.tool_call_message_id,
            created_at=derivation.created_at,
            inputs=inputs,
        )

    def _dataset_generation(
        self,
        session: Session,
        dataset_id: int,
        memo: dict[int, int],
    ) -> int:
        known = memo.get(dataset_id)
        if known is not None:
            return known
        input_ids = self._datasets.list_derivation_input_ids(session, dataset_id)
        if not input_ids:
            dataset = self._datasets.get(session, dataset_id)
            if dataset is not None:
                if dataset.ml_task_id:
                    task = MLTaskRepository().get(session, dataset.ml_task_id)
                    input_ids = list((task.result_payload or {}).get("source_dataset_ids", [])) if task else []
                if not input_ids and dataset.derived_from_dataset_id:
                    input_ids = [dataset.derived_from_dataset_id]
        generation = (
            1 + max(self._dataset_generation(session, input_id, memo) for input_id in input_ids)
            if input_ids
            else 0
        )
        memo[dataset_id] = generation
        return generation

    def _resolve_derivation_sources(
        self,
        session: Session,
        derivation: DatasetDerivationInput | None,
    ) -> list[DatasetRow]:
        if derivation is None:
            return []
        sources: list[DatasetRow] = []
        for source in derivation.inputs:
            row = self._datasets.get(session, source.dataset_id)
            if row is None:
                raise NotFoundError(f"Dataset '{source.dataset_id}' was not found.")
            sources.append(row)
        return sources

    def _create_dataset_derivation(
        self,
        session: Session,
        *,
        dataset_id: int,
        derivation: DatasetDerivationInput,
        now: datetime,
    ) -> None:
        self._datasets.create_derivation(
            session,
            derivation=DatasetDerivationRow(
                dataset_id=dataset_id,
                operation_name=derivation.operation_name,
                parameters_payload=dict(derivation.parameters_payload),
                agent_explanation=derivation.agent_explanation,
                tool_call_message_id=derivation.tool_call_message_id,
                origin_thread_id=derivation.origin_thread_id,
                created_at=now,
            ),
            inputs=[
                DatasetDerivationInputRow(
                    derivation_dataset_id=dataset_id,
                    input_dataset_id=source.dataset_id,
                    input_position=position,
                    alias=source.alias,
                )
                for position, source in enumerate(derivation.inputs)
            ],
        )

    def _resolve_project_id(
        self,
        session: Session,
        project_id: int | None,
        *,
        source_datasets: list[DatasetRow],
    ) -> int:
        source_project_ids = {source.project_id for source in source_datasets}
        if len(source_project_ids) > 1:
            raise ValidationError("Dataset derivation inputs must belong to one project.")
        source_project_id = next(iter(source_project_ids), None)
        normalized = project_id
        if normalized:
            if self._projects.get(session, normalized) is None:
                raise NotFoundError(f"Project '{normalized}' was not found.")
            if source_project_id is not None and source_project_id != normalized:
                raise ValidationError("Dataset derivation inputs do not belong to the provided project.")
            return normalized
        if source_project_id is not None:
            return source_project_id
        return self._projects.default_import_project(session).id

    def _is_discardable_dataset(self, row: DatasetRow) -> bool:
        return row.copied_from is None and row.ml_task_id is None

    def _is_service_owned_dataset_path(self, path: Path) -> bool:
        try:
            path.resolve().relative_to((self._paths.state / "datasets").resolve())
        except ValueError:
            return False
        return True

    def _has_dataset_references(self, session: Session, dataset_id: int) -> bool:
        return self._datasets.has_references(session, dataset_id)

    def _delete_dataset_derivation(self, session: Session, dataset_id: int) -> None:
        self._datasets.delete_derivation(session, dataset_id)
