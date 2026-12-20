from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy.orm import sessionmaker
from sqlmodel import Session

from ...exceptions import (
    DatasetSourceMissingError,
    ValidationError,
)
from ..dataset_inspection import DatasetInspection, InspectDatasetInput
from ..dataset_service import DatasetService
from ..ml.contracts import (
    ColumnSelection,
    DatasetSnapshotFact,
)
from ..ml.evaluation_policy import get_default_policy
from ..ml.registry import get_model_catalog_entry, get_model_service
from ..ml.trained_model_metadata import (
    parse_trained_model_metadata,
)
from ..ml.types import ApplyMode
from ..storage.models import (
    DatasetColumnBindingRow,
    DatasetRow,
    TrainedModelRow,
)
from ..storage.repositories import (
    DatasetColumnBindingRepository,
    TrainedModelRepository,
)
from .column_binding import (
    apply_columns_from_metadata,
    column_binding_error_message,
    feature_target_columns,
    normalize_columns,
    normalize_role_bindings,
    validate_feature_target_projection,
)
from .contracts import (
    ApplyWithFilesInput,
    CreateColumnBindingInput,
    FitWithEvaluateInput,
    TuneWithEvaluateInput,
    _ApplyContext,
    _ResolvedColumnBinding,
    _TrainingContext,
)
from .preparation import (
    build_dataset_snapshot,
)

if TYPE_CHECKING:
    pass


class ModelInputs:
    """Resolve column bindings and retained models against current, readable datasets."""

    def __init__(
        self, sessions: sessionmaker[Session], datasets: DatasetService, models: TrainedModelRepository
    ) -> None:
        self._session_factory = sessions
        self._dataset_service = datasets
        self._trained_models = models
        self._column_bindings = DatasetColumnBindingRepository()

    def create_column_binding(self, input_data: CreateColumnBindingInput) -> DatasetColumnBindingRow:
        dataset_id = input_data.dataset_id
        if not dataset_id:
            raise ValidationError("Column binding requires a dataset.")

        dataset, inspection = self._inspect_dataset(dataset_id)
        dataset_snapshot = build_dataset_snapshot(dataset, inspection)
        available_columns = {column.name for column in inspection.columns}
        catalog = get_model_catalog_entry(input_data.model_key) if input_data.model_key else None
        role_bindings = normalize_role_bindings(
            input_data.role_bindings,
            train_role_schema=catalog.train_role_schema if catalog is not None else None,
            inspection_column_names=[column.name for column in inspection.columns],
        )
        missing_by_role = {
            binding.role: [column for column in binding.columns if column not in available_columns]
            for binding in role_bindings
        }
        missing_by_role = {role: columns for role, columns in missing_by_role.items() if columns}
        if missing_by_role:
            raise ValidationError(
                column_binding_error_message(
                    missing_by_role=missing_by_role,
                    available_columns=[column.name for column in inspection.columns],
                )
            )
        validate_feature_target_projection(role_bindings)

        with self._session_factory() as session:
            row = self._column_bindings.create(
                session,
                DatasetColumnBindingRow(
                    dataset_id=dataset.id,
                    role_bindings=[binding.model_dump(mode="json") for binding in role_bindings],
                    dataset_snapshot_payload=dataset_snapshot.model_dump(mode="json"),
                    model_key=catalog.model_key if catalog is not None else None,
                    model_family=catalog.model_family.value if catalog is not None else None,
                    model_task_kind=catalog.model_task_kind.value if catalog is not None else None,
                    schema_version=2,
                ),
            )
            session.commit()
            session.refresh(row)
            return row

    def get_column_binding(self, binding_id: int) -> DatasetColumnBindingRow:
        with self._session_factory() as session:
            row = self._column_bindings.get(session, binding_id)
            if row is None:
                raise ValidationError("The selected column binding is invalid.")
            session.expunge(row)
            return row

    def for_training(
        self,
        input_data: FitWithEvaluateInput | TuneWithEvaluateInput,
    ) -> _TrainingContext:
        model_key = input_data.model_key
        binding = self._resolve_column_binding(input_data.binding_id, model_key=model_key)
        feature_columns = binding.feature_columns
        target_columns = binding.target_columns
        run_name = (input_data.run_name or "").strip()

        catalog = get_model_catalog_entry(model_key)
        requires_complete_target = any(
            role.name == "target" and role.required for role in catalog.train_role_schema.roles
        )
        if requires_complete_target and len(target_columns) != 1:
            raise ValidationError("The selected model requires exactly one target column.")

        return _TrainingContext(
            project_id=binding.dataset.project_id,
            dataset=binding.dataset,
            run_name=run_name or binding.dataset.name,
            catalog=catalog,
            train_role_bindings=list(binding.role_bindings),
            column_selection=ColumnSelection(
                feature_columns=feature_columns,
                target_columns=target_columns,
            ),
            evaluation_policy=get_default_policy(
                catalog.evaluation_kind,
                model_key=model_key,
                summary_metric_name=catalog.summary_metric_name,
                group_aware=get_model_service(model_key).uses_automatic_groups
                or any(role_binding.role == "group" and role_binding.columns for role_binding in binding.role_bindings),
            ),
            inspection=binding.inspection,
            dataset_snapshot=binding.dataset_snapshot,
        )

    def for_apply(self, input_data: ApplyWithFilesInput) -> _ApplyContext:
        trained_model_id = input_data.trained_model_id
        if not trained_model_id:
            raise ValidationError("Apply requires a trained model.")

        trained_model = self._resolve_apply_model(trained_model_id)
        catalog = get_model_catalog_entry(trained_model.model_key)
        if not catalog.supports_apply:
            raise ValidationError(f"Model '{trained_model.model_key}' does not support apply.")
        requested_mode = ApplyMode.FUTURE_HORIZON if input_data.horizon is not None else ApplyMode.ROWS
        if catalog.apply_mode is not requested_mode:
            raise ValidationError(f"Model '{trained_model.model_key}' requires {catalog.apply_mode.value} apply input.")
        if not trained_model.dataset_id:
            raise ValidationError("The selected trained model is not tied to a dataset.")
        metadata = parse_trained_model_metadata(trained_model.metadata_payload)
        if metadata is None or not metadata.train_role_bindings:
            raise ValidationError("The selected trained model does not contain a train role-binding contract.")

        dataset = self._dataset_service.get_dataset(trained_model.dataset_id)
        apply_columns = (
            normalize_columns(
                apply_columns_from_metadata(metadata),
                "apply",
            )
            if requested_mode is ApplyMode.ROWS
            else []
        )
        if not Path(dataset.source_path).exists():
            raise DatasetSourceMissingError("Dataset source file is missing.")
        return _ApplyContext(
            project_id=dataset.project_id,
            dataset=dataset,
            feature_columns=apply_columns,
            trained_model=trained_model,
            apply_mode=requested_mode,
        )

    def _resolve_apply_model(
        self,
        trained_model_id: int,
    ) -> TrainedModelRow:
        with self._session_factory() as session:
            trained_model = self._trained_models.get(session, trained_model_id)
            if trained_model is None:
                raise ValidationError("The selected trained model is invalid for the current dataset.")
            if not Path(trained_model.artifact_path).exists():
                raise ValidationError("The selected trained model artifact is missing.")
            session.expunge(trained_model)
            return trained_model

    def _resolve_column_binding(self, binding_id: int, *, model_key: str) -> _ResolvedColumnBinding:
        normalized_binding_id = binding_id
        if not normalized_binding_id:
            raise ValidationError("Training requires a column binding.")
        with self._session_factory() as session:
            binding = self._column_bindings.get(session, normalized_binding_id)
            if binding is None:
                raise ValidationError("The selected column binding is invalid.")
            session.expunge(binding)

        catalog = get_model_catalog_entry(model_key)
        role_bindings = normalize_role_bindings(
            binding.role_bindings,
            train_role_schema=catalog.train_role_schema,
        )
        validate_feature_target_projection(role_bindings)
        feature_columns, target_columns = feature_target_columns(role_bindings)

        dataset, inspection = self._inspect_dataset(binding.dataset_id)
        if binding.schema_version < 2 or not binding.dataset_snapshot_payload:
            raise ValidationError(
                "This column binding predates immutable Dataset identity. Re-create the column binding before training."
            )
        try:
            stored_snapshot = DatasetSnapshotFact.model_validate(binding.dataset_snapshot_payload)
        except Exception as exc:
            raise ValidationError(
                "The stored Dataset identity is invalid. Re-create the column binding before training."
            ) from exc
        current_snapshot = build_dataset_snapshot(dataset, inspection)
        if stored_snapshot.model_dump(exclude={"sampling_fingerprint"}) != current_snapshot.model_dump(
            exclude={"sampling_fingerprint"}
        ):
            raise ValidationError(
                "The Dataset contents changed after its column roles were bound. Re-create the column binding "
                "to review roles against the current data."
            )
        available_columns = {column.name for column in inspection.columns}
        missing_by_role = {
            role_binding.role: [column for column in role_binding.columns if column not in available_columns]
            for role_binding in role_bindings
        }
        missing_by_role = {role: columns for role, columns in missing_by_role.items() if columns}
        if missing_by_role:
            raise ValidationError("The stored column binding is invalid for the current dataset file.")
        return _ResolvedColumnBinding(
            dataset=dataset,
            role_bindings=role_bindings,
            feature_columns=feature_columns,
            target_columns=target_columns,
            inspection=inspection,
            dataset_snapshot=stored_snapshot,
        )

    def _inspect_dataset(self, dataset_id: int) -> tuple[DatasetRow, DatasetInspection]:
        dataset = self._dataset_service.get_dataset(dataset_id)
        if not Path(dataset.source_path).exists():
            raise DatasetSourceMissingError("Dataset source file is missing.")
        inspection = self._dataset_service.inspect_source_file(InspectDatasetInput(source_path=dataset.source_path))
        return dataset, inspection
