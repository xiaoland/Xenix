from __future__ import annotations

import json
import logging
import shutil
import threading
from collections.abc import Callable, Iterable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any

import duckdb
from opentelemetry import context as otel_context
from sqlalchemy.orm import sessionmaker
from sqlmodel import Field, Session, SQLModel

from ..config import AppPaths
from ..exceptions import InvalidStateTransitionError, NotFoundError, ValidationError, report_exception
from ..observability import extract_context, inject_context, record_counter, record_histogram, start_span
from .artifact_service import ArtifactService, RegisterArtifactInput
from .audit_contracts import ExecutionOrigin
from .ml.contracts import (
    ApplyTaskRequest,
    ApplyTaskResult,
    EvaluateTaskResult,
    FitTaskRequest,
    FitTaskResult,
    HyperparameterTuningTaskRequest,
    HyperparameterTuningTaskResult,
    TaskLogEntry,
    TrainingTaskResult,
)
from .ml.execution import MLWorkerRunner
from .ml.trained_model_metadata import (
    TrainedModelContextPayload,
    TrainedModelMetadata,
    artifact_file_name_from_path,
    build_artifact_file_name,
    build_save_note,
    build_saved_name,
)
from .ml.types import ModelCatalogEntry, ModelTaskKind
from .ml.worker_pool import MLWorkerPool
from .ml.worker_settings import MLWorkerSettingsService
from .storage.identity import reserve_ids
from .storage.layout import (
    dataset_apply_dir,
    dataset_model_dir,
    ml_task_root,
    task_input_dir,
    task_logs_path,
    task_models_dir,
    task_output_dir,
    task_request_path,
    task_result_path,
)
from .storage.models import (
    ArtifactKind,
    DatasetRow,
    DatasetSourceFormat,
    MLTaskArtifactKind,
    MLTaskArtifactRow,
    MLTaskRow,
    MLTaskStatus,
    MLTaskType,
    TrainedModelRow,
)
from .storage.repositories import (
    DatasetRepository,
    MLTaskRepository,
    ProjectRepository,
    TrainedModelRepository,
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _ordered_unique(values: Iterable[int]) -> list[int]:
    return list(dict.fromkeys(values))


def _get_model_catalog_entry(model_key: str) -> ModelCatalogEntry:
    from .ml.registry import get_model_catalog_entry

    return get_model_catalog_entry(model_key)


_TRANSITION_SOURCES = {
    MLTaskStatus.RUNNING: (MLTaskStatus.PENDING,),
    MLTaskStatus.SUCCEEDED: (MLTaskStatus.RUNNING,),
    MLTaskStatus.FAILED: (MLTaskStatus.RUNNING,),
    MLTaskStatus.CANCELLED: (MLTaskStatus.PENDING, MLTaskStatus.RUNNING),
}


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


class CreateMLTaskInput(SQLModel):
    origin: ExecutionOrigin | None = None
    id: int | None = None
    project_id: int
    dataset_id: int | None = None
    task_type: MLTaskType
    request_payload: dict[str, Any] = Field(default_factory=dict)


class StartMLTaskInput(SQLModel):
    ml_task_id: int


class MLTaskArtifactInput(SQLModel):
    artifact_kind: MLTaskArtifactKind
    absolute_path: str
    ready_to_open: bool = True


class CompleteMLTaskInput(SQLModel):
    ml_task_id: int
    result_payload: dict[str, Any] = Field(default_factory=dict)
    artifacts: list[MLTaskArtifactInput] = Field(default_factory=list)


class FailMLTaskInput(SQLModel):
    ml_task_id: int
    error_summary: str


class CancelMLTaskInput(SQLModel):
    ml_task_id: int


class MLTaskService:
    """负责一次任务从登记到本地发布。工作进程退出后，文件与记录都提交成功才通知监听者。"""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        paths: AppPaths,
        worker_runner: MLWorkerRunner | None = None,
        worker_settings_service: MLWorkerSettingsService | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._paths = paths
        self._projects = ProjectRepository()
        self._datasets = DatasetRepository()
        self._ml_tasks = MLTaskRepository()
        self._trained_models = TrainedModelRepository()
        self._artifact_service = ArtifactService(session_factory)
        self._worker_runner = worker_runner or MLWorkerPool(
            worker_settings_service or MLWorkerSettingsService(paths),
        )
        self._callbacks: list[Callable[[MLTaskRow], None]] = []
        self._lock = threading.Lock()
        self._trace_carriers: dict[int, dict[str, str]] = {}

    def register_completion_listener(self, callback: Callable[[MLTaskRow], None]) -> None:
        self._callbacks.append(callback)

    def create_ml_task(self, input_data: CreateMLTaskInput) -> MLTaskRow:
        now = _utc_now()
        row = MLTaskRow(
            project_id=input_data.project_id,
            dataset_id=input_data.dataset_id,
            task_type=input_data.task_type,
            status=MLTaskStatus.PENDING,
            request_payload=dict(input_data.request_payload),
            origin_thread_id=input_data.origin.thread_id if input_data.origin else None,
            origin_tool_call_message_id=input_data.origin.tool_call_message_id if input_data.origin else None,
            agent_explanation=input_data.origin.explanation if input_data.origin else None,
            submitted_parameters=input_data.origin.submitted_parameters if input_data.origin else None,
            created_at=now,
            updated_at=now,
        )

        if input_data.id is not None:
            row.id = input_data.id
        with self._session_factory() as session:
            project = self._projects.get(session, input_data.project_id)
            if project is None:
                raise NotFoundError(f"Project '{input_data.project_id}' was not found.")

            if input_data.dataset_id is not None:
                dataset = self._datasets.get(session, input_data.dataset_id)
                if dataset is None:
                    raise NotFoundError(f"Dataset '{input_data.dataset_id}' was not found.")
                if dataset.project_id != project.id:
                    raise ValidationError("ML task dataset does not belong to the provided project.")

            self._ml_tasks.create(session, row)
            session.commit()
            self._record_task(row)
            return row

    def set_request_payload(self, ml_task_id: int, request_payload: dict[str, Any]) -> MLTaskRow:
        """Persist a task's request payload once its task id is assigned."""

        with self._session_factory() as session:
            row = self._ml_tasks.get(session, ml_task_id)
            if row is None:
                raise NotFoundError(f"ML task '{ml_task_id}' was not found.")
            row.request_payload = dict(request_payload)
            session.add(row)
            session.commit()
            session.refresh(row)
            return row

    @property
    def max_concurrent_tasks(self) -> int:
        return max(1, int(getattr(self._worker_runner, "max_concurrent_tasks", 1)))

    def prepare_ml_task(self, ml_task_id: int) -> None:
        """Stage a pending task for dispatch: validate, write request, capture trace."""
        task = self.get_ml_task(ml_task_id)
        if task.status is not MLTaskStatus.PENDING:
            raise InvalidStateTransitionError(
                f"ML task '{ml_task_id}' must be pending before it can be submitted."
            )

        root = ml_task_root(self._paths, ml_task_id)
        root.mkdir(parents=True, exist_ok=True)
        task_input_dir(self._paths, ml_task_id).mkdir(parents=True, exist_ok=True)
        task_output_dir(self._paths, ml_task_id).mkdir(parents=True, exist_ok=True)
        task_models_dir(self._paths, ml_task_id).mkdir(parents=True, exist_ok=True)
        task_request_path(self._paths, ml_task_id).write_text(
            json.dumps(task.request_payload, indent=2, ensure_ascii=True),
            encoding="utf-8",
        )
        with self._lock:
            self._trace_carriers[ml_task_id] = inject_context({})

    def run_task(self, ml_task_id: int) -> MLTaskRow | None:
        """Execute a queued task to completion and notify completion listeners."""
        from .runtime_activity import activity_coordinator

        with self._lock:
            carrier = self._trace_carriers.pop(ml_task_id, {})
        token = otel_context.attach(extract_context(carrier)) if carrier else None
        try:
            with activity_coordinator.work(f"ml:{ml_task_id}"):
                return self._run_task(ml_task_id)
        finally:
            if token is not None:
                otel_context.detach(token)

    def start_ml_task(self, input_data: StartMLTaskInput) -> MLTaskRow:
        with self._session_factory() as session:
            updated = self._transition(session, input_data.ml_task_id, MLTaskStatus.RUNNING)
            session.commit()

        ml_task_root(self._paths, input_data.ml_task_id).mkdir(parents=True, exist_ok=True)
        self._record_task(updated)
        return updated

    def complete_ml_task(self, input_data: CompleteMLTaskInput) -> MLTaskRow:
        with self._session_factory() as session:
            row = self._transition(session, input_data.ml_task_id, MLTaskStatus.SUCCEEDED)
            completed = self._complete_row(session, row, input_data.result_payload, input_data.artifacts)
            session.commit()
            self._record_task(completed)
            return completed

    def fail_ml_task(self, input_data: FailMLTaskInput) -> MLTaskRow:
        error_summary = input_data.error_summary.strip()
        if not error_summary:
            raise ValidationError("ML task failure summary cannot be empty.")

        with self._session_factory() as session:
            failed = self._transition(session, input_data.ml_task_id, MLTaskStatus.FAILED, error_summary)
            session.commit()
            self._record_task(failed, error_type="MLTaskFailure")
            return failed

    def cancel_ml_task(self, input_data: CancelMLTaskInput) -> MLTaskRow:
        with self._session_factory() as session:
            cancelled = self._transition(session, input_data.ml_task_id, MLTaskStatus.CANCELLED)
            session.commit()
            self._record_task(cancelled)
            return cancelled

    def list_dataset_ml_tasks(self, dataset_id: int) -> list[MLTaskRow]:
        with self._session_factory() as session:
            return self._ml_tasks.list_by_dataset(session, dataset_id)

    def get_ml_task(self, ml_task_id: int) -> MLTaskRow:
        with self._session_factory() as session:
            row = self._ml_tasks.get(session, ml_task_id)
            if row is None:
                raise NotFoundError(f"ML task '{ml_task_id}' was not found.")
            return row

    def list_ml_task_artifacts(self, ml_task_id: int) -> list[MLTaskArtifactRow]:
        with self._session_factory() as session:
            return self._ml_tasks.list_artifacts(session, ml_task_id)

    def read_task_logs(self, ml_task_id: int) -> list[TaskLogEntry]:
        path = task_logs_path(self._paths, ml_task_id)
        if not path.exists():
            return []
        return [
            TaskLogEntry.model_validate_json(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def _run_task(self, ml_task_id: int) -> MLTaskRow | None:
        task = self.get_ml_task(ml_task_id)
        if task.status is not MLTaskStatus.PENDING:
            return task

        task_started_at = perf_counter()
        try:
            with start_span("ml.task", self._task_attributes(task)):
                try:
                    running_task = self.start_ml_task(StartMLTaskInput(ml_task_id=ml_task_id))
                except InvalidStateTransitionError:
                    return self.get_ml_task(ml_task_id)
                return_code = self._worker_runner.run(
                    self._resolve_entrypoint(running_task.task_type),
                    ml_task_root(self._paths, ml_task_id),
                    cancel_requested=lambda: self.get_ml_task(ml_task_id).status is MLTaskStatus.CANCELLED,
                )
                current = self.get_ml_task(ml_task_id)
                if current.status is not MLTaskStatus.RUNNING:
                    self._record_task_duration(current, task_started_at)
                    return current
                if return_code == 0:
                    finished = self._finalize_success(ml_task_id)
                else:
                    finished = self._finalize_failure(ml_task_id, return_code)
        except Exception as exc:
            current = self.get_ml_task(ml_task_id)
            if current.status is not MLTaskStatus.RUNNING:
                return current
            logging.getLogger(__name__).exception("Operation failed: %s", exc)
            try:
                finished = self.fail_ml_task(
                    FailMLTaskInput(ml_task_id=ml_task_id, error_summary=str(exc).strip() or type(exc).__name__)
                )
            except InvalidStateTransitionError:
                return self.get_ml_task(ml_task_id)
        self._record_task_duration(finished, task_started_at)
        self._notify_callbacks(finished)
        return finished

    def _resolve_entrypoint(self, task_type: MLTaskType) -> Callable[[str], None]:
        from .ml.operations import (
            run_apply_task,
            run_evaluate_task,
            run_fit_task,
            run_hyperparameter_tuning_task,
        )

        if task_type is MLTaskType.FIT:
            return run_fit_task
        if task_type is MLTaskType.HYPERPARAMETER_TUNING:
            return run_hyperparameter_tuning_task
        if task_type is MLTaskType.EVALUATE:
            return run_evaluate_task
        if task_type is MLTaskType.APPLY:
            return run_apply_task
        raise ValidationError(f"ML task type '{task_type.value}' is not executable in this workflow.")

    def _finalize_success(self, ml_task_id: int) -> MLTaskRow:
        """临时目录中准备产物，发布阶段再次检查任务状态，事务失败时撤销已发布的文件。"""
        with TemporaryDirectory(prefix=f"ml-finalize-{ml_task_id}-", dir=self._paths.temp) as directory:
            outputs = _StagedOutputs(Path(directory))
            with self._session_factory() as session:
                row = self._ml_tasks.get(session, ml_task_id)
                if row is None:
                    raise NotFoundError(f"ML task '{ml_task_id}' was not found.")
                if row.task_type is MLTaskType.FIT:
                    result_payload, artifacts = self._finalize_fit_task(session, row, outputs)
                elif row.task_type is MLTaskType.HYPERPARAMETER_TUNING:
                    result_payload, artifacts = self._finalize_tuning_task(session, row, outputs)
                elif row.task_type is MLTaskType.EVALUATE:
                    result_payload, artifacts = self._finalize_evaluate_task(row, outputs)
                elif row.task_type is MLTaskType.APPLY:
                    result_payload, artifacts = self._finalize_apply_task(session, row, outputs)
                else:
                    raise ValidationError(f"ML task type '{row.task_type.value}' cannot be finalized.")

            with self._session_factory() as session, ExitStack() as rollback:
                row = self._transition(session, ml_task_id, MLTaskStatus.SUCCEEDED)
                outputs.publish(rollback)
                if outputs.trained_model is not None:
                    model = self._trained_models.create(session, outputs.trained_model)
                    result_payload["trained_model_id"] = model.id
                if outputs.dataset is not None:
                    self._datasets.create(session, outputs.dataset)
                completed = self._complete_row(session, row, result_payload, artifacts)
                session.commit()
                rollback.pop_all()
                return completed

    def _finalize_fit_task(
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
        return self._finalize_training_task(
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

    def _finalize_tuning_task(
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
        return self._finalize_training_task(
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

    def _finalize_training_task(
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
        self._require_existing_path(evaluation_model_path)
        self._require_existing_path(final_model_path)
        if holdout_path is not None:
            self._require_existing_path(holdout_path)
        if export_path is not None:
            self._require_existing_path(export_path)
        if report_path is not None:
            self._require_existing_path(report_path)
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

    def _finalize_evaluate_task(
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

    def _finalize_apply_task(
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
        self._require_existing_path(output_path)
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

    def _finalize_failure(self, ml_task_id: int, return_code: int) -> MLTaskRow:
        result_path = task_result_path(self._paths, ml_task_id)
        error_summary = f"Worker process exited with code {return_code}."
        if result_path.exists():
            try:
                payload = json.loads(result_path.read_text(encoding="utf-8"))
                if isinstance(payload.get("error_summary"), str) and payload["error_summary"].strip():
                    error_summary = payload["error_summary"].strip()
            except json.JSONDecodeError:
                pass
        return self.fail_ml_task(FailMLTaskInput(ml_task_id=ml_task_id, error_summary=error_summary))

    def _complete_row(
        self,
        session: Session,
        row: MLTaskRow,
        result_payload: Mapping[str, Any],
        artifacts: list[MLTaskArtifactInput],
    ) -> MLTaskRow:
        persisted_artifacts: list[MLTaskArtifactRow] = []
        for artifact in artifacts:
            artifact_path = Path(artifact.absolute_path)
            self._require_existing_path(artifact_path)
            public_artifact = None
            if artifact.ready_to_open:
                public_artifact = self._artifact_service.register_artifact_in_session(
                    session,
                    RegisterArtifactInput(
                        title=self._public_artifact_title(row, artifact),
                        absolute_path=str(artifact_path.resolve()),
                        kind=self._public_artifact_kind(artifact.artifact_kind),
                        mime_type=self._artifact_mime_type(artifact_path),
                        metadata_payload={
                            "ml_task_id": row.id,
                            "ml_task_artifact_kind": artifact.artifact_kind.value,
                            **(
                                {
                                    "training_dataset_id": row.dataset_id,
                                    "source_dataset_ids": list(
                                        result_payload.get("source_dataset_ids", [])
                                    ),
                                    "source_artifact_ids": list(
                                        result_payload.get("source_artifact_ids", [])
                                    ),
                                    "result_dataset_id": result_payload.get(
                                        "result_dataset_id"
                                    ),
                                }
                                if artifact.artifact_kind
                                is MLTaskArtifactKind.APPLY_RESULT
                                else {}
                            ),
                        },
                        ready_to_open=True,
                    ),
                )
            persisted_artifacts.append(
                MLTaskArtifactRow(
                    ml_task_id=row.id,
                    artifact_kind=artifact.artifact_kind,
                    absolute_path=str(artifact_path),
                    artifact_id=public_artifact.id if public_artifact is not None else None,
                    ready_to_open=artifact.ready_to_open,
                    created_at=_utc_now(),
                )
            )

        return self._ml_tasks.save_result(
            session,
            row,
            dict(result_payload),
            persisted_artifacts,
        )

    @staticmethod
    def _public_artifact_kind(artifact_kind: MLTaskArtifactKind) -> ArtifactKind:
        return {
            MLTaskArtifactKind.MODEL: ArtifactKind.MODEL,
            MLTaskArtifactKind.TRAINING_REPORT: ArtifactKind.REPORT,
            MLTaskArtifactKind.EVALUATION_REPORT: ArtifactKind.REPORT,
            MLTaskArtifactKind.APPLY_RESULT: ArtifactKind.PREDICTION,
            MLTaskArtifactKind.EXPORT_FILE: ArtifactKind.FILE,
        }.get(artifact_kind, ArtifactKind.OTHER)

    @staticmethod
    def _public_artifact_title(row: MLTaskRow, artifact: MLTaskArtifactInput) -> str:
        label = artifact.artifact_kind.value.replace("_", " ").title()
        return f"{label} #{row.id}"

    @staticmethod
    def _artifact_mime_type(path: Path) -> str | None:
        return {
            ".csv": "text/csv",
            ".json": "application/json",
            ".parquet": "application/vnd.apache.parquet",
        }.get(path.suffix.lower())

    def _task_attributes(self, row: MLTaskRow) -> dict[str, Any]:
        return {
            "ml.task.type": row.task_type.value,
            "ml.task.status": row.status.value,
        }

    def _record_task(self, row: MLTaskRow, *, error_type: str | None = None) -> None:
        attributes = self._task_attributes(row)
        if error_type is not None:
            attributes["error.type"] = error_type
        record_counter("xenix.ml.task.count", attributes=attributes)

    def _record_task_duration(self, row: MLTaskRow, started_at: float) -> None:
        record_histogram(
            "xenix.ml.task.duration",
            (perf_counter() - started_at) * 1000,
            attributes=self._task_attributes(row),
            unit="ms",
        )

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

    def _notify_callbacks(self, task: MLTaskRow) -> None:
        for callback in list(self._callbacks):
            try:
                callback(task)
            except Exception as exc:
                report_exception(exc)
                continue

    def _require_existing_path(self, path: Path) -> None:
        if not path.exists():
            raise ValidationError(f"ML task artifact '{path}' does not exist.")

    def _transition(
        self, session: Session, ml_task_id: int, target: MLTaskStatus, error_summary: str | None = None
    ) -> MLTaskRow:
        updated = self._ml_tasks.update_status(
            session, ml_task_id, _TRANSITION_SOURCES[target], target, _utc_now(), error_summary
        )
        if updated is not None:
            return updated
        current = self._ml_tasks.get(session, ml_task_id)
        if current is None:
            raise NotFoundError(f"ML task '{ml_task_id}' was not found.")
        raise InvalidStateTransitionError(
            f"ML task transition from '{current.status.value}' to '{target.value}' is not allowed."
        )
