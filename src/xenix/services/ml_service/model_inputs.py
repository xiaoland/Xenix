from __future__ import annotations

from pathlib import Path

from pydantic import ValidationError as SchemaError
from sqlalchemy.orm import sessionmaker
from sqlmodel import Session

from ...exceptions import (
    DatasetSourceMissingError,
    ValidationError,
)
from ..dataset_inspection import DatasetInspection, InspectDatasetInput
from ..dataset_service import DatasetService
from ..ml.contracts import DatasetSnapshotFact, FitTaskRequest, HyperparameterTuningTaskRequest
from ..ml.evaluation_policy import get_default_policy
from ..ml.registry import get_model_catalog_entry, get_model_service
from ..ml.trained_model_metadata import parse_trained_model_metadata
from ..ml.types import ApplyMode
from ..storage.identity import reserve_ids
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
    normalize_columns,
    normalize_role_bindings,
    validate_role_columns,
)
from .contracts import (
    ApplyWithFilesInput,
    CreateColumnBindingInput,
    FitWithEvaluateInput,
    TuneWithEvaluateInput,
    _ApplyContext,
    _TrainingContext,
)
from .preparation import build_dataset_snapshot, build_training_request, validate_model_runtime_admission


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
        columns = [column.name for column in inspection.columns]
        catalog = get_model_catalog_entry(input_data.model_key) if input_data.model_key else None
        role_bindings = normalize_role_bindings(
            input_data.role_bindings,
            train_role_schema=catalog.train_role_schema if catalog is not None else None,
            inspection_column_names=columns,
        )
        validate_role_columns(role_bindings, columns, stored=False)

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
    ) -> FitTaskRequest | HyperparameterTuningTaskRequest:
        """Resolve the current model against the saved role names and the original dataset snapshot."""
        if not input_data.binding_id:
            raise ValidationError("Training requires a column binding.")
        binding = self.get_column_binding(input_data.binding_id)
        model = get_model_service(input_data.model_key)
        catalog = model.catalog_entry()
        roles = normalize_role_bindings(binding.role_bindings, train_role_schema=catalog.train_role_schema)
        dataset, inspection = self._inspect_dataset(binding.dataset_id)
        snapshot = self._verified_snapshot(binding, dataset, inspection)
        validate_role_columns(roles, [column.name for column in inspection.columns], stored=True)
        context = _TrainingContext(
            project_id=dataset.project_id,
            dataset=dataset,
            run_name=(input_data.run_name or "").strip() or dataset.name,
            catalog=catalog,
            train_role_bindings=roles,
            evaluation_policy=get_default_policy(
                catalog.evaluation_kind,
                model_key=input_data.model_key,
                summary_metric_name=catalog.summary_metric_name,
                group_aware=model.uses_automatic_groups or any(role.role == "group" for role in roles),
            ),
            inspection=inspection,
            dataset_snapshot=snapshot,
        )

        if isinstance(input_data, FitWithEvaluateInput):
            validate_model_runtime_admission(context)
        elif not catalog.supports_hyperparameter_tuning:
            raise ValidationError(f"Model '{input_data.model_key}' does not support hyperparameter tuning.")
        try:
            parameters = (
                model.validate_params(input_data.params)
                if isinstance(input_data, FitWithEvaluateInput)
                else model.validate_param_grid(input_data.param_grid)
            )
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

        return build_training_request(
            task_id=reserve_ids(self._session_factory)[0],
            context=context,
            parameters=parameters,
            tuning=isinstance(input_data, TuneWithEvaluateInput),
            dataset_service=self._dataset_service,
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
                metadata.required_apply_columns(),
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

    @staticmethod
    def _verified_snapshot(
        binding: DatasetColumnBindingRow, dataset: DatasetRow, inspection: DatasetInspection
    ) -> DatasetSnapshotFact:
        if binding.schema_version < 2 or not binding.dataset_snapshot_payload:
            raise ValidationError(
                "This column binding predates immutable Dataset identity. Re-create the column binding before training."
            )
        try:
            stored_snapshot = DatasetSnapshotFact.model_validate(binding.dataset_snapshot_payload)
        except SchemaError as exc:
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
        return stored_snapshot

    def _inspect_dataset(self, dataset_id: int) -> tuple[DatasetRow, DatasetInspection]:
        dataset = self._dataset_service.get_dataset(dataset_id)
        if not Path(dataset.source_path).exists():
            raise DatasetSourceMissingError("Dataset source file is missing.")
        inspection = self._dataset_service.inspect_source_file(InspectDatasetInput(source_path=dataset.source_path))
        return dataset, inspection
