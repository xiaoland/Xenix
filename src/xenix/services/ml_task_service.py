from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any

from opentelemetry import context as otel_context
from sqlalchemy.orm import sessionmaker
from sqlmodel import Field, Session, SQLModel

from ..config import AppPaths
from ..exceptions import InvalidStateTransitionError, NotFoundError, ValidationError, report_exception
from ..observability import extract_context, inject_context, record_counter, record_histogram, start_span
from .artifact_service import ArtifactService, RegisterArtifactInput
from .audit_contracts import ExecutionOrigin
from .ml.contracts import (
    TaskLogEntry,
)
from .ml.execution import MLWorkerRunner
from .ml.worker_pool import MLWorkerPool
from .ml_result_preparation import MLResultPreparer, MLTaskArtifactInput as MLTaskArtifactInput, require_artifact
from .ml.worker_settings import MLWorkerSettingsService
from .storage.layout import (
    ml_task_root,
    task_input_dir,
    task_logs_path,
    task_models_dir,
    task_output_dir,
    task_request_path,
    task_result_path,
)
from .storage.models import (
    utc_now,
    ArtifactKind,
    MLTaskArtifactKind,
    MLTaskArtifactRow,
    MLTaskRow,
    MLTaskStatus,
    MLTaskType,
)
from .storage.repositories import (
    DatasetRepository,
    MLTaskRepository,
    ProjectRepository,
    TrainedModelRepository,
)


_TRANSITION_SOURCES = {
    MLTaskStatus.RUNNING: (MLTaskStatus.PENDING,),
    MLTaskStatus.SUCCEEDED: (MLTaskStatus.RUNNING,),
    MLTaskStatus.FAILED: (MLTaskStatus.RUNNING,),
    MLTaskStatus.CANCELLED: (MLTaskStatus.PENDING, MLTaskStatus.RUNNING),
}


class CreateMLTaskInput(SQLModel):
    origin: ExecutionOrigin | None = None
    id: int | None = None
    project_id: int
    dataset_id: int | None = None
    task_type: MLTaskType
    request_payload: dict[str, Any] = Field(default_factory=dict)


class StartMLTaskInput(SQLModel):
    ml_task_id: int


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
        self._results = MLResultPreparer(session_factory, paths)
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
        now = utc_now()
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
            with self._session_factory() as session:
                row = self._ml_tasks.get(session, ml_task_id)
                if row is None:
                    raise NotFoundError(f"ML task '{ml_task_id}' was not found.")
                prepared = self._results.prepare(session, row, Path(directory))
            outputs = prepared.outputs

            with self._session_factory() as session, ExitStack() as rollback:
                row = self._transition(session, ml_task_id, MLTaskStatus.SUCCEEDED)
                outputs.publish(rollback)
                if outputs.trained_model is not None:
                    model = self._trained_models.create(session, outputs.trained_model)
                    prepared.payload["trained_model_id"] = model.id
                if outputs.dataset is not None:
                    self._datasets.create(session, outputs.dataset)
                completed = self._complete_row(session, row, prepared.payload, prepared.artifacts)
                session.commit()
                rollback.pop_all()
                return completed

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
            require_artifact(artifact_path)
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
                    created_at=utc_now(),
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

    def _notify_callbacks(self, task: MLTaskRow) -> None:
        for callback in list(self._callbacks):
            try:
                callback(task)
            except Exception as exc:
                report_exception(exc)
                continue

    def _transition(
        self, session: Session, ml_task_id: int, target: MLTaskStatus, error_summary: str | None = None
    ) -> MLTaskRow:
        updated = self._ml_tasks.update_status(
            session, ml_task_id, _TRANSITION_SOURCES[target], target, utc_now(), error_summary
        )
        if updated is not None:
            return updated
        current = self._ml_tasks.get(session, ml_task_id)
        if current is None:
            raise NotFoundError(f"ML task '{ml_task_id}' was not found.")
        raise InvalidStateTransitionError(
            f"ML task transition from '{current.status.value}' to '{target.value}' is not allowed."
        )
