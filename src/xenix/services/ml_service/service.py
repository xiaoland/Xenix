from __future__ import annotations

import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Never

from sqlalchemy.orm import sessionmaker
from sqlmodel import Session

from ...config import AppPaths
from ...exceptions import (
    NotFoundError,
    ValidationError,
    report_exception,
)
from ..dataset_service import DatasetService
from ..ml.contracts import (
    ApplyModelPayload,
    ApplyTaskRequest,
    FitTaskRequest,
    ForecastOptions,
    HyperparameterTuningPayload,
    HyperparameterTuningTaskRequest,
    ManualTrainingPayload,
    TaskContinuationPlan,
    TaskLogEntry,
)
from ..ml.registry import get_model_catalog_entry, get_model_service, list_model_catalog
from ..ml.types import ApplyMode, ModelCatalogEntry, ModelFamily
from ..ml_task_service import CancelMLTaskInput, MLTaskService
from ..storage.identity import reserve_ids
from ..storage.models import (
    DatasetColumnBindingRow,
    JobDomain,
    MLTaskArtifactRow,
    MLTaskRow,
    MLTaskStatus,
    MLTaskType,
    TrainedModelRow,
)
from ..storage.repositories import (
    MLTaskRepository,
    TrainedModelRepository,
)
from .contracts import (
    ApplySourceInput,
    ApplyWithFilesInput,
    BulkTuneWithEvaluateInput,
    CreateColumnBindingInput,
    FitWithEvaluateInput,
    MLTaskDetails,
    MLTaskGroup,
    TuneWithEvaluateInput,
)
from .model_inputs import ModelInputs
from .preparation import (
    build_apply_input_files,
    build_text_preparation_input,
    build_trained_model_context,
    materialize_inline_apply_rows,
    validate_model_runtime_admission,
)
from .submission import TaskSubmission

if TYPE_CHECKING:
    from ..job_scheduler import JobScheduler


class MLService:
    """将绑定的数据和模型选择提交为后台任务。训练返回根任务，模型和评估按任务身份查询。"""

    def __init__(
        self,
        paths: AppPaths,
        session_factory: sessionmaker[Session],
        dataset_service: DatasetService,
        ml_task_service: MLTaskService,
        scheduler: JobScheduler | None = None,
    ) -> None:
        self._paths = paths
        self._session_factory = session_factory
        self._dataset_service = dataset_service
        self._ml_task_service = ml_task_service
        self._scheduler = scheduler or self._build_default_scheduler()
        self._tasks = MLTaskRepository()
        self._trained_models = TrainedModelRepository()
        self._inputs = ModelInputs(session_factory, dataset_service, self._trained_models)
        self._submission = TaskSubmission(session_factory, ml_task_service, self._trained_models, self._scheduler)
        self._ml_task_service.register_completion_listener(self._submission.on_completion)

    def _build_default_scheduler(self) -> JobScheduler:
        from ..job_scheduler import JobScheduler
        from ..ml_job_handler import MLJobHandler

        scheduler = JobScheduler(
            self._session_factory,
            [MLJobHandler(self._ml_task_service)],
        )
        scheduler.start()
        return scheduler

    def list_models(self) -> list[ModelCatalogEntry]:
        return list_model_catalog()

    def get_model(self, model_key: str) -> ModelCatalogEntry:
        return get_model_catalog_entry(model_key)

    def create_column_binding(self, input_data: CreateColumnBindingInput) -> DatasetColumnBindingRow:
        """Freeze the dataset snapshot and role assignments before accepting a training request."""
        return self._inputs.create_column_binding(input_data)

    def get_column_binding(self, binding_id: int) -> DatasetColumnBindingRow:
        return self._inputs.get_column_binding(binding_id)

    def fit_with_evaluate(self, input_data: FitWithEvaluateInput) -> MLTaskRow:
        context = self._inputs.for_training(input_data)
        validate_model_runtime_admission(context)
        model_service = get_model_service(input_data.model_key)
        try:
            params_model = model_service.validate_params(input_data.params)
        except Exception as exc:
            raise ValidationError(str(exc)) from exc

        request = FitTaskRequest(
            task_id=reserve_ids(self._session_factory)[0],
            project_id=context.project_id,
            dataset_id=context.dataset.id,
            dataset_source_path=context.dataset.source_path,
            evaluation_kind=context.catalog.evaluation_kind,
            train_role_bindings=[binding.model_dump(mode="json") for binding in context.train_role_bindings],
            evaluation_policy=context.evaluation_policy,
            dataset_snapshot=context.dataset_snapshot,
            forecast_options=(
                ForecastOptions.model_validate(params_model.model_dump(mode="python"))
                if context.catalog.model_family is ModelFamily.FORECASTING
                else None
            ),
            text_preparation=build_text_preparation_input(
                self._dataset_service,
                context,
                params_model,
            ),
            continuation_plan=(
                TaskContinuationPlan(next_operation=MLTaskType.EVALUATE.value)
                if context.catalog.supports_evaluation
                else None
            ),
            manual_training=ManualTrainingPayload(
                model_key=input_data.model_key,
                params=params_model.model_dump(mode="json", by_alias=True),
            ),
            trained_model_context=build_trained_model_context(context),
        )
        return self._submission.submit(request, origin=input_data.origin)

    def tune_with_evaluate(self, input_data: TuneWithEvaluateInput) -> MLTaskRow:
        context = self._inputs.for_training(input_data)
        if not context.catalog.supports_hyperparameter_tuning:
            raise ValidationError(f"Model '{input_data.model_key}' does not support hyperparameter tuning.")
        model_service = get_model_service(input_data.model_key)
        try:
            param_grid_model = model_service.validate_param_grid(input_data.param_grid)
        except Exception as exc:
            raise ValidationError(str(exc)) from exc

        request = HyperparameterTuningTaskRequest(
            task_id=reserve_ids(self._session_factory)[0],
            project_id=context.project_id,
            dataset_id=context.dataset.id,
            dataset_source_path=context.dataset.source_path,
            evaluation_kind=context.catalog.evaluation_kind,
            train_role_bindings=[binding.model_dump(mode="json") for binding in context.train_role_bindings],
            evaluation_policy=context.evaluation_policy,
            dataset_snapshot=context.dataset_snapshot,
            forecast_options=(
                ForecastOptions.model_validate(param_grid_model.model_dump(mode="python"))
                if context.catalog.model_family is ModelFamily.FORECASTING
                else None
            ),
            continuation_plan=(
                TaskContinuationPlan(next_operation=MLTaskType.EVALUATE.value)
                if context.catalog.supports_evaluation
                else None
            ),
            hyperparameter_tuning=HyperparameterTuningPayload(
                model_key=input_data.model_key,
                param_grid=param_grid_model.model_dump(mode="json", by_alias=True),
            ),
            trained_model_context=build_trained_model_context(context),
        )
        return self._submission.submit(request, origin=input_data.origin)

    def bulk_tune_with_evaluate(self, input_data: BulkTuneWithEvaluateInput) -> list[MLTaskRow]:
        tasks: list[MLTaskRow] = []
        for selection in input_data.selections:
            tasks.append(
                self.tune_with_evaluate(
                    TuneWithEvaluateInput(
                        binding_id=input_data.binding_id,
                        run_name=input_data.run_name,
                        model_key=selection.model_key,
                        param_grid=selection.param_grid,
                    )
                )
            )
        return tasks

    def task_group(self, task_ids: list[int]) -> MLTaskGroup:
        """一次读取请求的任务、已发布模型及关联评估，供轮询和事后查询共用。"""
        with self._session_factory() as session:
            by_id = self._tasks.by_id(session, task_ids)
            models = self._trained_models.by_task(session, task_ids)
            extra: list[int] = []
            seen = set(task_ids)
            for key in task_ids:
                model = models.get(key)
                evaluation_id = model.evaluation_task_id if model else None
                if evaluation_id is not None and evaluation_id not in seen:
                    extra.append(evaluation_id)
                    seen.add(evaluation_id)
            if extra:
                by_id.update(self._tasks.by_id(session, extra))
            for key in [*task_ids, *extra]:
                if key not in by_id:
                    raise NotFoundError(f"ML task '{key}' was not found.")
            return MLTaskGroup([by_id[key] for key in task_ids], [by_id[key] for key in extra], models)

    def task_artifacts(self, task_id: int) -> list[MLTaskArtifactRow]:
        return self._ml_task_service.list_ml_task_artifacts(task_id)

    def task_logs(self, task_id: int) -> list[TaskLogEntry]:
        return self._ml_task_service.read_task_logs(task_id)

    def get_task_details(self, ml_task_id: int) -> MLTaskDetails:
        task = self._ml_task_service.get_ml_task(ml_task_id)
        artifacts = self.task_artifacts(ml_task_id)
        logs = self.task_logs(ml_task_id)
        return MLTaskDetails(task=task, artifacts=artifacts, logs=logs)

    def cancel_task(self, ml_task_id: int) -> MLTaskRow:
        if self._scheduler.request_cancel(JobDomain.ML, ml_task_id):
            return self._ml_task_service.get_ml_task(ml_task_id)
        return self._ml_task_service.cancel_ml_task(CancelMLTaskInput(ml_task_id=ml_task_id))

    def list_dataset_tasks(self, dataset_id: int) -> list[MLTaskRow]:
        return self._ml_task_service.list_dataset_ml_tasks(dataset_id)

    def list_dataset_trained_models(self, dataset_id: int) -> list[TrainedModelRow]:
        with self._session_factory() as session:
            return self._trained_models.list_by_dataset(session, dataset_id)

    def get_trained_model(self, trained_model_id: int) -> TrainedModelRow | None:
        with self._session_factory() as session:
            trained_model = self._trained_models.get(session, trained_model_id)
            if trained_model is not None:
                session.expunge(trained_model)
            return trained_model

    def get_trained_model_by_ml_task(self, ml_task_id: int) -> TrainedModelRow | None:
        with self._session_factory() as session:
            trained_model = self._trained_models.get_by_ml_task(session, ml_task_id)
            if trained_model is not None:
                session.expunge(trained_model)
            return trained_model

    def wait_for_task(
        self,
        task_id: int,
        *,
        cancel_requested: Callable[[], bool],
        timeout_seconds: float,
    ) -> MLTaskRow | None:
        """等待指定任务成功。超时返回 None，任务继续。失败或被取消时抛出 ValidationError。

        cancel_requested 为真会尝试取消这一个任务并抛出 ValidationError，不追踪后续评估。
        """
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            if cancel_requested():
                self._cancel_wait([task_id])
            task = self._ml_task_service.get_ml_task(task_id)
            if task.status in {MLTaskStatus.SUCCEEDED, MLTaskStatus.FAILED, MLTaskStatus.CANCELLED}:
                if task.status is not MLTaskStatus.SUCCEEDED:
                    raise _unsuccessful_task_error(task)
                return task
            time.sleep(0.1)
        return None

    def wait_for_training_models(
        self,
        root_task_ids: list[int],
        *,
        cancel_requested: Callable[[], bool],
        timeout_seconds: float,
    ) -> MLTaskGroup | None:
        """等待全部模型与计划中的评估。超时返回 None，可用原任务编号调用 task_group 继续查询。

        cancel_requested 为真时，尝试取消本次查询可见的未结束根任务及评估并抛出 ValidationError。
        任一任务失败或被取消也抛出 ValidationError，其他任务继续。已提交的成果保留。
        """
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            group = self.task_group(root_task_ids)
            if cancel_requested():
                self._cancel_wait(
                    [task.id for task in group.tasks if task.status in {MLTaskStatus.PENDING, MLTaskStatus.RUNNING}]
                )
            for task in group.tasks:
                if task.status in {MLTaskStatus.FAILED, MLTaskStatus.CANCELLED}:
                    raise _unsuccessful_task_error(task)
            if group.training_complete:
                return group
            time.sleep(0.1)
        return None

    def _cancel_wait(self, task_ids: list[int]) -> Never:
        for task_id in task_ids:
            try:
                self.cancel_task(task_id)
            except Exception as exc:
                report_exception(exc)
        raise ValidationError("Agent run was cancelled.")

    def apply(self, input_data: ApplyWithFilesInput) -> MLTaskRow:
        apply_context = self._inputs.for_apply(input_data)
        input_sources = list(input_data.input_sources)
        input_sources.extend(ApplySourceInput(source_path=path) for path in input_data.input_files)
        inline_path = (
            materialize_inline_apply_rows(
                self._dataset_service,
                apply_context.feature_columns,
                input_data.input_rows,
            )
            if apply_context.apply_mode is ApplyMode.ROWS
            else None
        )
        if inline_path is not None:
            input_sources.append(ApplySourceInput(source_path=str(inline_path)))
        input_files = (
            build_apply_input_files(
                self._paths,
                self._dataset_service,
                apply_context.feature_columns,
                input_sources,
            )
            if apply_context.apply_mode is ApplyMode.ROWS
            else []
        )
        request = ApplyTaskRequest(
            task_id=reserve_ids(self._session_factory)[0],
            project_id=apply_context.project_id,
            dataset_id=apply_context.dataset.id,
            dataset_source_path=apply_context.dataset.source_path,
            feature_columns=apply_context.feature_columns,
            apply_model=ApplyModelPayload(
                trained_model_id=apply_context.trained_model.id,
                model_key=apply_context.trained_model.model_key,
                trained_model_artifact_path=apply_context.trained_model.artifact_path,
            ),
            input_files=input_files,
            forecast_horizon=input_data.horizon,
        )
        return self._submission.submit(request, origin=input_data.origin)


def _unsuccessful_task_error(task: MLTaskRow) -> ValidationError:
    message = f"ML task '{task.id}' finished with status '{task.status.value}'."
    if task.error_summary:
        message = f"{message} {task.error_summary}"
    return ValidationError(message)
