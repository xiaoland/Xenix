from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sqlalchemy.orm import sessionmaker
from sqlmodel import Session

from ...exceptions import (
    ValidationError,
)
from ..audit_contracts import ExecutionOrigin
from ..ml.contracts import (
    CandidateMetrics,
    EvaluateModelPayload,
    EvaluateTaskRequest,
    EvaluateTaskResult,
    MLRequest,
)
from ..ml.trained_model_metadata import (
    parse_trained_model_metadata,
    with_evaluation,
    with_evaluation_task,
)
from ..ml_task_service import CreateMLTaskInput, MLTaskService
from ..storage.identity import reserve_ids
from ..storage.models import (
    JobDomain,
    MLTaskRow,
    MLTaskStatus,
    MLTaskType,
)
from ..storage.repositories import (
    TrainedModelRepository,
)
from .contracts import (
    requires_evaluation,
)

if TYPE_CHECKING:
    from ..job_scheduler import JobScheduler


class TaskSubmission:
    """Persist requests, link follow-up evaluations and enqueue only after the link is durable."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        tasks: MLTaskService,
        models: TrainedModelRepository,
        scheduler: JobScheduler,
    ) -> None:
        self._session_factory = sessions
        self._ml_task_service = tasks
        self._trained_models = models
        self._scheduler = scheduler

    def submit(self, request: MLRequest, *, origin: ExecutionOrigin | None) -> MLTaskRow:
        """先登记任务并关联模型，再放行调度，避免快速评估先于关联记录完成。"""
        created = self._ml_task_service.create_ml_task(
            CreateMLTaskInput(
                id=request.task_id,
                origin=origin,
                project_id=request.project_id,
                dataset_id=request.dataset_id,
                task_type=request.task_type,
                request_payload=request.model_dump(mode="json"),
            )
        )
        if isinstance(request, EvaluateTaskRequest):
            self._attach_evaluation_task_to_trained_model(request.evaluate_model.trained_model_id, created.id)
        self._ml_task_service.prepare_ml_task(created.id)
        self._scheduler.enqueue(JobDomain.ML, created.task_type.value, created.id)
        return created

    def on_completion(self, task: MLTaskRow) -> None:
        if task.status is not MLTaskStatus.SUCCEEDED:
            return
        if task.task_type in {MLTaskType.FIT, MLTaskType.HYPERPARAMETER_TUNING}:
            self._submit_follow_up_evaluation(task)
        elif task.task_type is MLTaskType.EVALUATE:
            self._update_evaluated_trained_model(task)

    def _submit_follow_up_evaluation(self, task: MLTaskRow) -> None:
        if not requires_evaluation(task):
            return
        request_payload = task.request_payload
        model = self._evaluation_model(task)
        evaluate_request = EvaluateTaskRequest(
            task_id=reserve_ids(self._session_factory)[0],
            project_id=request_payload["project_id"],
            dataset_id=request_payload["dataset_id"],
            dataset_source_path=request_payload["dataset_source_path"],
            evaluation_kind=request_payload["evaluation_kind"],
            train_role_bindings=request_payload["train_role_bindings"],
            evaluation_policy=request_payload["evaluation_policy"],
            dataset_snapshot=request_payload["dataset_snapshot"],
            forecast_options=request_payload.get("forecast_options"),
            evaluate_model=model,
        )
        origin = (
            ExecutionOrigin(
                thread_id=task.origin_thread_id,
                tool_call_message_id=task.origin_tool_call_message_id,
                explanation=task.agent_explanation,
                submitted_parameters=task.submitted_parameters or {},
            )
            if task.origin_thread_id and task.agent_explanation
            else None
        )
        self.submit(evaluate_request, origin=origin)

    @staticmethod
    def _evaluation_model(task: MLTaskRow) -> EvaluateModelPayload:
        """从已发布的训练结果恢复评估输入，旧记录可能只保留一个模型文件。"""
        result_payload = task.result_payload or {}
        trained_model_id = result_payload.get("trained_model_id")
        canonical_model_path = result_payload.get("canonical_model_artifact_path")
        evaluation_model_path = result_payload.get("evaluation_model_artifact_path") or canonical_model_path
        holdout_artifact_path = result_payload.get("holdout_artifact_path")
        model_key = result_payload.get("model_key")
        if (
            not isinstance(trained_model_id, int)
            or not isinstance(evaluation_model_path, str)
            or not evaluation_model_path
            or not isinstance(holdout_artifact_path, str)
            or not holdout_artifact_path
            or not isinstance(model_key, str)
            or not model_key
        ):
            raise ValidationError("Training result is missing the references required for evaluation.")

        return EvaluateModelPayload(
            trained_model_id=trained_model_id,
            model_key=model_key,
            trained_model_artifact_path=evaluation_model_path,
            holdout_artifact_path=holdout_artifact_path,
        )

    def _update_evaluated_trained_model(self, task: MLTaskRow) -> None:
        result_payload = task.result_payload or {}
        request_payload = task.request_payload
        with self._session_factory() as session:
            evaluated_model_id = request_payload.get("evaluate_model", {}).get("trained_model_id")
            if not isinstance(evaluated_model_id, int):
                return
            new_metrics = EvaluateTaskResult.model_validate(result_payload).evaluation
            if new_metrics is not None:
                self._update_trained_model_metadata_with_evaluation(
                    session,
                    evaluated_model_id,
                    new_metrics,
                    evaluation_ml_task_id=task.id,
                )
            session.commit()

    def _update_trained_model_metadata_with_evaluation(
        self,
        session: Session,
        trained_model_id: int,
        evaluation: CandidateMetrics,
        *,
        evaluation_ml_task_id: int | None = None,
    ) -> None:
        trained_model = self._trained_models.get(session, trained_model_id)
        if trained_model is None:
            return
        metadata = parse_trained_model_metadata(trained_model.metadata_payload)
        if metadata is None:
            return
        self._trained_models.update_metadata(
            session,
            trained_model.id,
            with_evaluation(
                metadata,
                evaluation,
                evaluation_ml_task_id=evaluation_ml_task_id,
            ).model_dump(mode="json"),
            _now(),
        )

    def _attach_evaluation_task_to_trained_model(
        self,
        trained_model_id: int,
        evaluation_ml_task_id: int,
    ) -> None:
        with self._session_factory() as session:
            trained_model = self._trained_models.get(session, trained_model_id)
            if trained_model is None:
                return
            metadata = parse_trained_model_metadata(trained_model.metadata_payload)
            if metadata is None:
                return
            self._trained_models.update_metadata(
                session,
                trained_model.id,
                with_evaluation_task(metadata, evaluation_ml_task_id).model_dump(mode="json"),
                _now(),
            )
            session.commit()


def _now() -> datetime:
    return datetime.now(timezone.utc)
