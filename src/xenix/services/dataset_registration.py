from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlmodel import Session

from ..exceptions import NotFoundError, ValidationError
from .dataset_contracts import (
    DatasetDerivationInput,
)
from .dataset_materialization import PreparedSource
from .storage.models import (
    ConversationThreadRow,
    DatasetDerivationInputRow,
    DatasetDerivationRow,
    DatasetImportRow,
    DatasetRow,
    DatasetSourceFormat,
    DatasetWorkbookRow,
)
from .storage.repositories import DatasetRepository, ProjectRepository


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class _DatasetOrigin:
    project_id: int
    parent_id: int | None = None
    import_id: int | None = None
    workbook_id: int | None = None


class DatasetRegistration:
    """Attach prepared tables and their common origin inside the caller's transaction."""

    def __init__(self, datasets: DatasetRepository) -> None:
        self._datasets = datasets
        self._projects = ProjectRepository()

    def register_source(self, session: Session, source: PreparedSource) -> None:
        now = _utc_now()
        origin = self._register_origin(session, source, now)
        for table in source.tables:
            row = DatasetRow(
                id=table.item.dataset_id,
                project_id=origin.project_id,
                name=table.item.name,
                source_path=str(table.path),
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
            if source.request.derivation is not None:
                self._create_dataset_derivation(
                    session,
                    dataset_id=row.id,
                    derivation=source.request.derivation,
                    now=now,
                )

    def _register_origin(self, session: Session, source: PreparedSource, now: datetime) -> _DatasetOrigin:
        input_data = source.request
        derivation = input_data.derivation
        derivation_sources = self._resolve_derivation_sources(session, derivation)
        derived_from: DatasetRow | None = None
        if input_data.derived_from_dataset_id:
            derived_from = self._datasets.get(session, input_data.derived_from_dataset_id)
            if derived_from is None:
                raise NotFoundError(f"Dataset '{input_data.derived_from_dataset_id}' was not found.")
            if derivation is not None and derived_from.id not in {source.id for source in derivation_sources}:
                raise ValidationError("The compatibility parent must be one of the derivation inputs.")
        elif derivation_sources:
            unique_source_ids = {source.id for source in derivation_sources}
            if len(unique_source_ids) == 1:
                derived_from = derivation_sources[0]
        source_datasets = derivation_sources or ([derived_from] if derived_from else [])
        if derivation is not None and not source_datasets:
            # Generated data has no file to import; it belongs to the conversation's project.
            thread = session.get(ConversationThreadRow, derivation.origin_thread_id) if derivation.origin_thread_id else None
            project_id = input_data.project_id or (thread.project_id if thread else None)
            return _DatasetOrigin(self._resolve_project_id(session, project_id, source_datasets=[]))
        project_id = self._resolve_project_id(
            session,
            input_data.project_id,
            source_datasets=source_datasets,
        )
        if source_datasets:
            return _DatasetOrigin(project_id, parent_id=derived_from.id if derived_from else None)

        return self._register_import(session, source, project_id, now)

    def _register_import(
        self, session: Session, source: PreparedSource, project_id: int, now: datetime
    ) -> _DatasetOrigin:
        source_path, source_format, tables = source.source_path, source.source_format, source.tables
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
            import_id=import_row.id,
            workbook_id=workbook_row.id if workbook_row else None,
        )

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
