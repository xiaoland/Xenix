from __future__ import annotations

from collections.abc import Collection, Iterator
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
from sqlalchemy.orm import sessionmaker
from sqlmodel import Session

from ..config import AppPaths
from ..exceptions import NotFoundError, ValidationError
from . import dataset_files
from .dataset_contracts import (
    DatasetAttachmentInput as DatasetAttachmentInput,
)
from .dataset_contracts import (
    DatasetAuditInputPresentation as DatasetAuditInputPresentation,
)
from .dataset_contracts import (
    DatasetAuditPresentation as DatasetAuditPresentation,
)
from .dataset_contracts import (
    DatasetDerivationInput as DatasetDerivationInput,
)
from .dataset_contracts import (
    DatasetDerivationSourceInput as DatasetDerivationSourceInput,
)
from .dataset_contracts import (
    DatasetSourcePresentation as DatasetSourcePresentation,
)
from .dataset_contracts import (
    ExportDatasetCopyInput as ExportDatasetCopyInput,
)
from .dataset_contracts import (
    MaterializeManualApplyCsvInput as MaterializeManualApplyCsvInput,
)
from .dataset_contracts import (
    RegisterDatasetInput as RegisterDatasetInput,
)
from .dataset_contracts import (
    RegisteredDatasetAttachment as RegisteredDatasetAttachment,
)
from .dataset_contracts import (
    RegisteredDatasetAttachmentItem as RegisteredDatasetAttachmentItem,
)
from .dataset_contracts import (
    RegisteredDatasetSummary as RegisteredDatasetSummary,
)
from .dataset_contracts import (
    RenameDatasetInput as RenameDatasetInput,
)
from .dataset_inspection import (
    DatasetAttachmentMetadata,
    DatasetInspection,
    InspectDatasetInput,
    inspect_attachment_metadata_file,
    inspect_dataset_file,
)
from .dataset_materialization import DatasetBatch
from .dataset_provenance import DatasetProvenance
from .dataset_registration import DatasetRegistration
from .storage.models import (
    DatasetRow,
)
from .storage.repositories import DatasetRepository
from .storage.repositories.audit import AuditRepository


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class DatasetService:
    """登记时按工作表生成托管副本并一次提交，预览和对话附件从同一副本读取。"""

    def __init__(self, session_factory: sessionmaker[Session], paths: AppPaths) -> None:
        self._session_factory = session_factory
        self._paths = paths
        self._datasets = DatasetRepository()
        self._audit = AuditRepository()
        self._registration = DatasetRegistration(self._datasets)
        self._provenance = DatasetProvenance(self._session_factory, self._datasets)

    def register_dataset(self, input_data: RegisterDatasetInput) -> DatasetRow:
        """Register a source file by materializing an app-owned Parquet copy.

        The returned DatasetRow's source_path and source_format describe the
        app-owned Parquet copy, not the caller's original file; the original
        provenance is preserved on the paired DatasetImportRow.
        """
        return self.get_dataset(self.register_dataset_attachment(input_data).dataset_id)

    def register_dataset_attachment(self, input_data: RegisterDatasetInput) -> RegisteredDatasetAttachment:
        """登记一个文件的全部工作表。再次传入同一路径会新建副本，复用已有表请传 dataset_id。"""
        with self.prepare_batch() as batch:
            receipt = batch.stage(input_data)
            with self._session_factory() as session, batch.register_in(session):
                session.commit()
            return receipt

    @contextmanager
    def prepare_batch(self) -> Iterator[DatasetBatch]:
        """逐个准备副本，退出时清理所有未提交文件。将整批交给 append_user_message 与消息一起提交。"""
        with ExitStack() as cleanup:
            yield DatasetBatch(self._session_factory, self._paths, cleanup, self._registration.register_source)

    def inspect_source_file(self, input_data: InspectDatasetInput) -> DatasetInspection:
        return dataset_files.inspect_source(input_data, inspect_dataset_file, "inspect_source_file")

    def inspect_attachment_metadata(self, input_data: InspectDatasetInput) -> DatasetAttachmentMetadata:
        return dataset_files.inspect_source(input_data, inspect_attachment_metadata_file, "inspect_attachment_metadata")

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

    def list_workspace_datasets(
        self,
        project_id: int | None,
        *,
        thread_id: int | None = None,
    ) -> list[RegisteredDatasetSummary]:
        """项目数据优先，再按时间逆序补齐本会话的附件、生成和引用数据。移动会话保留可复用数据。"""
        with self._session_factory() as session:
            rows = self._datasets.list_by_project(session, project_id) if project_id is not None else []
            by_id = {row.id: row for row in rows}
            if thread_id is not None:
                for row in self._audit.thread_datasets(session, thread_id):
                    by_id.setdefault(row.id, row)
            return [RegisteredDatasetSummary.from_row(row) for row in by_id.values()]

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

        return self._provenance.get_dataset_audit(dataset_id)

    def resolve_dataset_audits_for_tool_call(
        self,
        tool_call_message_id: int,
    ) -> list[DatasetAuditPresentation]:
        """Resolve generated Dataset evidence by its originating ToolCall."""

        if not tool_call_message_id:
            return []
        return self.resolve_dataset_audits_for_tool_calls([tool_call_message_id])

    def resolve_dataset_audits_for_tool_calls(
        self,
        tool_call_message_ids: Collection[int],
    ) -> list[DatasetAuditPresentation]:
        """Resolve generated Dataset evidence for a set of originating ToolCalls."""

        return self._provenance.resolve_dataset_audits_for_tool_calls(tool_call_message_ids)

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

        return self._provenance.source(dataset_id)

    def get_dataset_by_ml_task(self, ml_task_id: int) -> DatasetRow | None:
        with self._session_factory() as session:
            return self._datasets.get_by_ml_task(session, ml_task_id)

    def materialize_manual_apply_csv(self, input_data: MaterializeManualApplyCsvInput) -> Path:
        return dataset_files.materialize_manual_apply_csv(self._paths, input_data)

    def export_dataset_copy(self, input_data: ExportDatasetCopyInput) -> Path:
        return dataset_files.export_dataset_copy(self.get_dataset, input_data)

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
