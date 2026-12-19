"""Worker result validation and preparation before local publication."""

from __future__ import annotations

import json
import shutil
from collections.abc import Iterable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import duckdb
from sqlalchemy.orm import sessionmaker
from sqlmodel import Session, SQLModel

from ..config import AppPaths
from ..exceptions import NotFoundError, ValidationError
from .ml.contracts import (
    ApplyTaskRequest,
    ApplyTaskResult,
    EvaluateTaskResult,
    FitTaskRequest,
    FitTaskResult,
    HyperparameterTuningTaskRequest,
    HyperparameterTuningTaskResult,
    TrainingTaskResult,
)
from .ml.trained_model_metadata import (
    TrainedModelContextPayload,
    TrainedModelMetadata,
    artifact_file_name_from_path,
    build_artifact_file_name,
    build_save_note,
    build_saved_name,
)
from .ml.types import ModelCatalogEntry, ModelTaskKind
from .storage.identity import reserve_ids
from .storage.layout import (
    dataset_apply_dir,
    dataset_model_dir,
    task_models_dir,
    task_output_dir,
    task_result_path,
)
from .storage.models import (
    DatasetRow,
    DatasetSourceFormat,
    MLTaskArtifactKind,
    MLTaskRow,
    MLTaskType,
    TrainedModelRow,
)
from .storage.repositories import (
    DatasetRepository,
)


def _ordered_unique(values: Iterable[int]) -> list[int]:
    return list(dict.fromkeys(values))


def _get_model_catalog_entry(model_key: str) -> ModelCatalogEntry:
    from .ml.registry import get_model_catalog_entry

    return get_model_catalog_entry(model_key)


class MLTaskArtifactInput(SQLModel):
    artifact_kind: MLTaskArtifactKind
    absolute_path: str
    ready_to_open: bool = True


@dataclass
class _StagedOutputs:
    """Files and registrations prepared by one candidate for successful publication."""

    directory: Path
    files: dict[Path, Path] = field(default_factory=dict)
    trained_model: TrainedModelRow | None = None
    dataset: DatasetRow | None = None

    def stage(self, destination: Path) -> Path:
        path = self.directory / f"{len(self.files)}{destination.suffix}"
        self.files[destination] = path
        return path

    def publish(self, rollback: ExitStack) -> None:
        for destination, staged in self.files.items():
            destination.parent.mkdir(parents=True, exist_ok=True)
            staged.replace(destination)
            rollback.callback(destination.unlink, missing_ok=True)


@dataclass(frozen=True)
class PreparedMLResult:
    """Validated worker output and a publication plan. No final filenames or rows have been published."""

    payload: dict[str, Any]
    artifacts: list[MLTaskArtifactInput]
    outputs: _StagedOutputs


def require_artifact(path: Path) -> None:
    if not path.exists():
        raise ValidationError(f"ML task artifact '{path}' does not exist.")


class MLResultPreparer:
    """Materialize worker results in a caller-owned staging directory.

    Reads source records and reserves identities. Only MLTaskService may transition the task,
    publish staged files, register outputs and notify listeners after commit.
    """

    def __init__(self, session_factory: sessionmaker[Session], paths: AppPaths) -> None:
        self._session_factory = session_factory
        self._paths = paths
        self._datasets = DatasetRepository()

    def prepare(self, session: Session, row: MLTaskRow, directory: Path) -> PreparedMLResult:
        outputs = _StagedOutputs(directory)
        if row.task_type is MLTaskType.FIT:
            result_payload, artifacts = self._prepare_fit_task(session, row, outputs)
        elif row.task_type is MLTaskType.HYPERPARAMETER_TUNING:
            result_payload, artifacts = self._prepare_tuning_task(session, row, outputs)
        elif row.task_type is MLTaskType.EVALUATE:
            result_payload, artifacts = self._prepare_evaluate_task(row, outputs)
        elif row.task_type is MLTaskType.APPLY:
            result_payload, artifacts = self._prepare_apply_task(session, row, outputs)
        else:
            raise ValidationError(f"ML task type '{row.task_type.value}' cannot be finalized.")
        return PreparedMLResult(result_payload, artifacts, outputs)

    def _prepare_fit_task(
        self,
        session: Session,
        row: MLTaskRow,
        outputs: _StagedOutputs,
    ) -> tuple[dict[str, Any], list[MLTaskArtifactInput]]:
        request = FitTaskRequest.model_validate(row.request_payload)
        trained_model_context = self._resolve_trained_model_context(session, row, request.trained_model_context)
        result = FitTaskResult.model_validate_json(task_result_path(self._paths, row.id).read_text(encoding="utf-8"))
        if result.error_summary:
            raise ValidationError(result.error_summary)
        return self._prepare_training_task(
            session,
            row,
            outputs,
            trained_model_context=trained_model_context,
            result=result,
            forecast_options_json=(
                request.forecast_options.model_dump(mode="json")
                if request.forecast_options is not None
                else None
            ),
            extra_metadata_fields={"training_params": dict(result.params)},
        )

    def _prepare_tuning_task(
        self,
        session: Session,
        row: MLTaskRow,
        outputs: _StagedOutputs,
    ) -> tuple[dict[str, Any], list[MLTaskArtifactInput]]:
        request = HyperparameterTuningTaskRequest.model_validate(row.request_payload)
        trained_model_context = self._resolve_trained_model_context(session, row, request.trained_model_context)
        result = HyperparameterTuningTaskResult.model_validate_json(
            task_result_path(self._paths, row.id).read_text(encoding="utf-8")
        )
        if result.error_summary:
            raise ValidationError(result.error_summary)
        return self._prepare_training_task(
            session,
            row,
            outputs,
            trained_model_context=trained_model_context,
            result=result,
            forecast_options_json=(
                request.forecast_options.model_dump(mode="json")
                if request.forecast_options is not None
                else None
            ),
            extra_metadata_fields={
                "best_params": dict(result.best_params),
                "tuning_grid": {
                    str(key): list(values)
                    for key, values in request.hyperparameter_tuning.param_grid.items()
                },
            },
        )

    def _prepare_training_task(
        self,
        session: Session,
        row: MLTaskRow,
        outputs: _StagedOutputs,
        *,
        trained_model_context: TrainedModelContextPayload,
        result: TrainingTaskResult,
        forecast_options_json: dict[str, Any] | None,
        extra_metadata_fields: Mapping[str, Any],
    ) -> tuple[dict[str, Any], list[MLTaskArtifactInput]]:
        evaluation_model_path = Path(result.model_artifact_path)
        final_model_path = Path(result.final_model_artifact_path) if result.final_model_artifact_path else evaluation_model_path
        holdout_path = Path(result.holdout_artifact_path) if result.holdout_artifact_path else None
        export_path = Path(result.export_artifact_path) if result.export_artifact_path else None
        report_path = Path(result.report_artifact_path) if result.report_artifact_path else None
        require_artifact(evaluation_model_path)
        require_artifact(final_model_path)
        if holdout_path is not None:
            require_artifact(holdout_path)
        if export_path is not None:
            require_artifact(export_path)
        if report_path is not None:
            require_artifact(report_path)
        catalog_entry = _get_model_catalog_entry(result.model_key)
        training_scopes = result.training_scopes
        model_display_name = catalog_entry.display_name
        artifact_file_name = build_artifact_file_name(
            trained_model_context.run_name,
            model_display_name,
            row.created_at,
            row.id,
        )
        destination_dir = (
            dataset_model_dir(self._paths, row.dataset_id)
            if row.dataset_id is not None else task_models_dir(self._paths, row.id)
        )
        canonical_path = destination_dir / artifact_file_name
        shutil.copy2(final_model_path, outputs.stage(canonical_path))
        metadata = TrainedModelMetadata(
            model_key=result.model_key,
            evaluation_kind=trained_model_context.evaluation_kind or catalog_entry.evaluation_kind.value,
            model_family=trained_model_context.model_family or catalog_entry.model_family.value,
            model_task_kind=trained_model_context.model_task_kind or catalog_entry.model_task_kind.value,
            supports_evaluation=catalog_entry.supports_evaluation,
            supports_apply=catalog_entry.supports_apply,
            apply_mode=catalog_entry.apply_mode.value,
            forecast_options=forecast_options_json,
            model_display_name=model_display_name,
            display_name=model_display_name,
            saved_name=build_saved_name(
                trained_model_context.run_name,
                model_display_name,
                row.created_at,
            ),
            artifact_file_name=artifact_file_name_from_path(str(canonical_path)),
            save_note=build_save_note(model_display_name),
            training_operation=row.task_type.value,
            source_run_name=trained_model_context.run_name,
            source_dataset_name=trained_model_context.dataset_name,
            source_dataset_file_name=trained_model_context.dataset_file_name,
            train_role_bindings=[dict(binding) for binding in trained_model_context.train_role_bindings],
            apply_role_schema=dict(trained_model_context.apply_role_schema),
            result_contract=dict(trained_model_context.result_contract),
            dataset_row_count=trained_model_context.dataset_row_count,
            dataset_column_count=trained_model_context.dataset_column_count,
            preview_columns=list(trained_model_context.preview_columns),
            preview_rows=[list(row_values) for row_values in trained_model_context.preview_rows],
            evaluation_model_training_scope=(
                training_scopes.evaluation_model
                if training_scopes is not None
                else ("holdout_train_split" if result.final_model_artifact_path else None)
            ),
            apply_model_training_scope=(
                training_scopes.apply_model
                if training_scopes is not None
                else ("all_eligible_rows" if result.final_model_artifact_path else None)
            ),
            **extra_metadata_fields,
        )
        outputs.trained_model = TrainedModelRow(
            dataset_id=row.dataset_id,
            ml_task_id=row.id,
            model_key=result.model_key,
            problem_kind=catalog_entry.problem_kind,
            artifact_path=str(canonical_path),
            metadata_payload=metadata.model_dump(mode="json"),
        )
        payload = result.model_dump(mode="json")
        payload["canonical_model_artifact_path"] = str(canonical_path)
        payload["evaluation_model_artifact_path"] = str(evaluation_model_path)
        if (
            export_path is not None
            and "table" in catalog_entry.result_contract.train_result_kinds
        ):
            payload["result_dataset_id"] = self._materialize_fit_result_dataset(
                session=session,
                row=row,
                outputs=outputs,
                source_csv_path=export_path,
                result_name_suffix=self._fit_result_name_suffix(catalog_entry.model_task_kind),
            )
        artifacts = [
            MLTaskArtifactInput(artifact_kind=MLTaskArtifactKind.MODEL, absolute_path=str(canonical_path)),
        ]
        if holdout_path is not None:
            artifacts.append(
                MLTaskArtifactInput(
                    artifact_kind=MLTaskArtifactKind.HOLDOUT_DATA,
                    absolute_path=str(holdout_path),
                    ready_to_open=False,
                )
            )
        if export_path is not None:
            artifacts.append(
                MLTaskArtifactInput(
                    artifact_kind=MLTaskArtifactKind.EXPORT_FILE,
                    absolute_path=str(export_path),
                )
            )
        if report_path is not None:
            artifacts.append(
                MLTaskArtifactInput(
                    artifact_kind=MLTaskArtifactKind.TRAINING_REPORT,
                    absolute_path=str(report_path),
                )
            )
        return payload, artifacts

    def _prepare_evaluate_task(
        self, row: MLTaskRow, outputs: _StagedOutputs
    ) -> tuple[dict[str, Any], list[MLTaskArtifactInput]]:
        result = EvaluateTaskResult.model_validate_json(
            task_result_path(self._paths, row.id).read_text(encoding="utf-8")
        )
        if result.error_summary:
            raise ValidationError(result.error_summary)
        payload = result.model_dump(mode="json")
        report_path = task_output_dir(self._paths, row.id) / "evaluation-report.json"
        outputs.stage(report_path).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        return payload, [
            MLTaskArtifactInput(
                artifact_kind=MLTaskArtifactKind.EVALUATION_REPORT,
                absolute_path=str(report_path),
                ready_to_open=True,
            )
        ]

    def _prepare_apply_task(
        self,
        session: Session,
        row: MLTaskRow,
        outputs: _StagedOutputs,
    ) -> tuple[dict[str, Any], list[MLTaskArtifactInput]]:
        request = ApplyTaskRequest.model_validate(row.request_payload)
        result = ApplyTaskResult.model_validate_json(
            task_result_path(self._paths, row.id).read_text(encoding="utf-8")
        )
        if result.error_summary:
            raise ValidationError(result.error_summary)

        output_path = Path(result.output_file_path)
        require_artifact(output_path)
        destination_dir = (
            dataset_apply_dir(self._paths, row.dataset_id)
            if row.dataset_id is not None else task_output_dir(self._paths, row.id)
        )
        canonical_path = destination_dir / f"{row.id}-apply-results.csv"
        staged_csv = outputs.stage(canonical_path)
        shutil.copy2(output_path, staged_csv)
        training_dataset = self._datasets.get(session, row.dataset_id) if row.dataset_id is not None else None
        if training_dataset is None:
            raise NotFoundError(f"Dataset '{row.dataset_id}' was not found.")
        source_dataset_ids = (
            [row.dataset_id]
            if request.forecast_horizon is not None and row.dataset_id is not None
            else _ordered_unique(
                input_file.dataset_id
                for input_file in request.input_files
                if input_file.dataset_id
            )
        )
        source_artifact_ids = _ordered_unique(
            input_file.artifact_id
            for input_file in request.input_files
            if input_file.artifact_id
        )
        lineage_dataset_id = (
            row.dataset_id
            if request.forecast_horizon is not None
            else (source_dataset_ids[0] if len(source_dataset_ids) == 1 else None)
        )
        lineage_dataset = (
            self._datasets.get(session, lineage_dataset_id)
            if lineage_dataset_id is not None
            else None
        )
        if lineage_dataset_id is not None and lineage_dataset is None:
            raise NotFoundError(f"Dataset '{lineage_dataset_id}' was not found.")
        result_name_owner = lineage_dataset or training_dataset
        result_dataset_id = reserve_ids(self._session_factory)[0]
        result_dataset_path = self._materialize_apply_result_dataset(
            source_csv_path=staged_csv,
            dataset_id=result_dataset_id,
            outputs=outputs,
        )
        dataset_row = DatasetRow(
            id=result_dataset_id,
            project_id=row.project_id,
            name=(
                f"{result_name_owner.name} forecast results"
                if request.forecast_horizon is not None
                else f"{result_name_owner.name} apply results"
            ),
            source_path=str(result_dataset_path),
            source_format=DatasetSourceFormat.PARQUET,
            copied_from=None,
            copied_at=None,
            derived_from_dataset_id=lineage_dataset_id,
            ml_task_id=row.id,
        )
        outputs.dataset = dataset_row
        payload = result.model_dump(mode="json")
        payload["canonical_output_path"] = str(canonical_path)
        payload["result_dataset_id"] = dataset_row.id
        with duckdb.connect(database=":memory:") as connection:
            schema = connection.execute(
                "DESCRIBE SELECT * FROM read_parquet(?)", [str(outputs.files[result_dataset_path])]
            ).fetchall()
        payload["columns"] = [{"name": column[0], "type": column[1]} for column in schema]
        payload["row_count"] = result.summary.row_count
        payload["input_file_count"] = result.summary.input_file_count
        payload["prediction_column_name"] = result.summary.prediction_column_name
        payload["source_dataset_ids"] = source_dataset_ids
        payload["source_artifact_ids"] = source_artifact_ids
        artifacts = [
            MLTaskArtifactInput(
                artifact_kind=MLTaskArtifactKind.APPLY_RESULT,
                absolute_path=str(canonical_path),
                ready_to_open=True,
            )
        ]
        return payload, artifacts

    def _materialize_apply_result_dataset(
        self, *, source_csv_path: Path, dataset_id: int, outputs: _StagedOutputs
    ) -> Path:
        output_path = self._paths.state / "datasets" / "derived" / f"{dataset_id}.parquet"
        with duckdb.connect(database=":memory:") as connection:
            connection.execute(
                "COPY (SELECT * FROM read_csv_auto("
                f"{self._sql_string(str(source_csv_path))})) "
                f"TO {self._sql_string(str(outputs.stage(output_path)))} (FORMAT PARQUET)"
            )
        return output_path

    def _materialize_fit_result_dataset(
        self,
        *,
        session: Session,
        row: MLTaskRow,
        outputs: _StagedOutputs,
        source_csv_path: Path,
        result_name_suffix: str,
    ) -> int:
        if row.dataset_id is None:
            raise ValidationError("A derived ML result Dataset requires a source Dataset.")
        source_dataset = self._datasets.get(session, row.dataset_id)
        if source_dataset is None:
            raise NotFoundError(f"Dataset '{row.dataset_id}' was not found.")
        result_dataset_id = reserve_ids(self._session_factory)[0]
        result_dataset_path = self._materialize_apply_result_dataset(
            source_csv_path=source_csv_path,
            dataset_id=result_dataset_id,
            outputs=outputs,
        )
        outputs.dataset = DatasetRow(
            id=result_dataset_id,
            project_id=row.project_id,
            name=f"{source_dataset.name} {result_name_suffix}",
            source_path=str(result_dataset_path),
            source_format=DatasetSourceFormat.PARQUET,
            derived_from_dataset_id=source_dataset.id,
            ml_task_id=row.id,
        )
        return result_dataset_id

    def _fit_result_name_suffix(self, task_kind: ModelTaskKind) -> str:
        suffixes = {
            ModelTaskKind.SEGMENTER: "cluster assignments",
            ModelTaskKind.RECOMMENDER: "recommendations",
            ModelTaskKind.TEXT_ANALYZER: "text analysis",
            ModelTaskKind.RETRIEVER: "retrieval results",
        }
        return suffixes.get(task_kind, "analysis results")

    def _sql_string(self, value: str) -> str:
        return "'" + value.replace("'", "''") + "'"

    def _resolve_trained_model_context(
        self,
        session: Session,
        row: MLTaskRow,
        request_context: TrainedModelContextPayload | None,
    ) -> TrainedModelContextPayload:
        if request_context is not None:
            return request_context
        dataset = self._datasets.get(session, row.dataset_id) if row.dataset_id is not None else None
        dataset_name = dataset.name if dataset is not None else ""
        dataset_file_name = Path(dataset.source_path).name if dataset is not None else ""
        context_name = dataset_name or str(row.id)
        return TrainedModelContextPayload(
            run_name=context_name,
            dataset_name=dataset_name,
            dataset_file_name=dataset_file_name,
            train_role_bindings=[],
            apply_role_schema={},
            result_contract={},
            dataset_row_count=0,
            dataset_column_count=0,
            preview_columns=[],
            preview_rows=[],
        )
