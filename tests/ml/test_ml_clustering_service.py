from __future__ import annotations
from tests.support.paths import FIXTURES_ROOT

from hashlib import sha256
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, current_thread
from time import monotonic, sleep
from typing import Any

import polars as pl
import pytest
from sqlalchemy import event
from sqlmodel import select


from xenix.config import ensure_app_dirs, get_app_paths
from xenix.exceptions import ValidationError
from xenix.services.dataset_service import DatasetService, RegisterDatasetInput
from xenix.services.ml.contracts import EvaluateTaskResult
from xenix.services.audit_contracts import ExecutionOrigin
from xenix.services.storage.models import ConversationThreadRow
from xenix.services.ml_service import (
    ApplySourceInput,
    ApplyWithFilesInput,
    CreateColumnBindingInput,
    FitWithEvaluateInput,
    MLService,
)
from xenix.services.ml_task_service import CreateMLTaskInput, FailMLTaskInput, MLTaskService
from xenix.services.job_scheduler import JobScheduler
from xenix.services.ml_job_handler import MLJobHandler
from xenix.services.storage import StorageBootstrapService
from xenix.services.storage.layout import dataset_model_dir
from xenix.services.storage.models import ArtifactRow, JobDomain, JobRow, JobStatus
from xenix.services.storage.models import MLTaskArtifactKind, MLTaskStatus, MLTaskType
from xenix.services.ml.trained_model_metadata import parse_trained_model_metadata

pytestmark = pytest.mark.slow


FIXTURES = FIXTURES_ROOT / "ml_cf_service"
TRAIN_PATH = FIXTURES / "segment_train.csv"
APPLY_PATH = FIXTURES / "segment_apply.csv"
TRAIN_SHA256 = "29f04b70690660525437d05bc39716947bac792151d511934ce879c431deffb7"
APPLY_SHA256 = "582f80327ac6858a6f4880889472f85cdf7cae3be0607028e5b9087da0700043"
FEATURES = ["visits_90d", "avg_order_value", "return_rate", "channel"]


class _InlineWorkerRunner:
    max_dispatch_threads = 1

    def run(
        self,
        entrypoint: Any,
        task_dir: Path,
        *,
        cancel_requested: Any | None = None,
    ) -> int:
        if cancel_requested is not None and cancel_requested():
            return -15
        entrypoint(str(task_dir))
        return 0


def _services(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("XENIX_APP_HOME", str(tmp_path / "xenix-home"))
    paths = ensure_app_dirs(get_app_paths())
    storage = StorageBootstrapService().initialize(paths)
    datasets = DatasetService(storage.session_factory, paths)
    tasks = MLTaskService(
        storage.session_factory,
        paths,
        worker_runner=_InlineWorkerRunner(),
    )
    ml = MLService(paths, storage.session_factory, datasets, tasks)
    return storage, datasets, tasks, ml


def _wait_for_terminal(tasks: MLTaskService, task_id: str, timeout: float = 20.0):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        task = tasks.get_ml_task(task_id)
        if task.status in {
            MLTaskStatus.SUCCEEDED,
            MLTaskStatus.FAILED,
            MLTaskStatus.CANCELLED,
        }:
            return task
        sleep(0.02)
    raise AssertionError(f"ML task {task_id} did not finish within {timeout} seconds")


def _wait_for_evaluation_id(ml: MLService, trained_model_id: str, timeout: float = 20.0) -> str:
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        trained_model = ml.get_trained_model(trained_model_id)
        metadata = parse_trained_model_metadata(
            trained_model.metadata_payload if trained_model is not None else None
        )
        if metadata is not None and metadata.evaluation_ml_task_id:
            return metadata.evaluation_ml_task_id
        sleep(0.02)
    raise AssertionError("The clustering analyzer never received its evaluation-task reference")


def _register_dataset(datasets: DatasetService, source: Path, *, project_id: str | None = None):
    return datasets.register_dataset(
        RegisterDatasetInput(
            source_path=str(source.resolve()),
            project_id=project_id,
            name=source.stem,
        )
    )


def _binding(ml: MLService, dataset_id: str, model_key: str):
    return ml.create_column_binding(
        CreateColumnBindingInput(
            dataset_id=dataset_id,
            model_key=model_key,
            role_bindings=[{"role": "feature", "columns": FEATURES}],
        )
    )


def _fit(
    ml: MLService,
    tasks: MLTaskService,
    *,
    binding_id: str,
    model_key: str,
    params: dict[str, Any],
    origin: ExecutionOrigin | None = None,
):
    task = ml.fit_with_evaluate(
        FitWithEvaluateInput(
            binding_id=binding_id,
            run_name="Clustering trustworthiness acceptance",
            origin=origin,
            model_key=model_key,
            params=params,
        )
    )
    completed = _wait_for_terminal(tasks, task.id)
    assert completed.status is MLTaskStatus.SUCCEEDED, completed.error_summary
    return completed


@pytest.fixture
def scheduled_clustering(storage, app_paths):
    datasets = DatasetService(storage.session_factory, app_paths)
    tasks = MLTaskService(storage.session_factory, app_paths, worker_runner=_InlineWorkerRunner())
    scheduler = JobScheduler(storage.session_factory, [MLJobHandler(tasks)])
    ml = MLService(app_paths, storage.session_factory, datasets, tasks, scheduler)
    dataset = _register_dataset(datasets, TRAIN_PATH)
    binding = _binding(ml, dataset.id, "clustering.kmeans")
    scheduler.start()
    try:
        yield tasks, scheduler, ml, FitWithEvaluateInput(binding_id=binding.id, model_key="clustering.kmeans")
    finally:
        scheduler.shutdown()


@pytest.mark.parametrize("winner", [MLTaskStatus.CANCELLED, MLTaskStatus.FAILED, "publication_error"])
def test_unsuccessful_fit_leaves_no_published_results_or_followup(
    scheduled_clustering, app_paths, storage, monkeypatch, winner,
) -> None:
    tasks, scheduler, ml, request = scheduled_clustering
    if winner == "publication_error":
        def reject_registration(*args, **kwargs):
            raise TimeoutError()

        monkeypatch.setattr(tasks._artifact_service, "register_artifact_in_session", reject_registration)
        task = ml.fit_with_evaluate(request)
    else:
        prepared, resume = Event(), Event()
        prepare = tasks._results.prepare

        def pause_after_staging(*args, **kwargs):
            result = prepare(*args, **kwargs)
            prepared.set()
            assert resume.wait(20)
            return result

        monkeypatch.setattr(tasks._results, "prepare", pause_after_staging)
        task = ml.fit_with_evaluate(request)
        try:
            assert prepared.wait(20)
            assert list(app_paths.temp.glob(f"ml-finalize-{task.id}-*/*.parquet"))
            if winner is MLTaskStatus.CANCELLED:
                scheduler.request_cancel(JobDomain.ML, task.id)
            else:
                with pytest.raises(ValidationError, match="failure summary cannot be empty"):
                    tasks.fail_ml_task(FailMLTaskInput(ml_task_id=task.id, error_summary="  "))
                tasks.fail_ml_task(FailMLTaskInput(ml_task_id=task.id, error_summary="task failed"))
        finally:
            resume.set()

    assert scheduler.wait_idle(20)
    final = tasks.get_ml_task(task.id)
    expected = MLTaskStatus.FAILED if winner == "publication_error" else winner
    assert final.status is expected
    if winner == "publication_error":
        assert final.error_summary == "TimeoutError"
    assert final.result_payload is None
    assert tasks.list_ml_task_artifacts(task.id) == []
    assert ml.get_trained_model_by_ml_task(task.id) is None
    assert [row.id for row in tasks.list_dataset_ml_tasks(task.dataset_id)] == [task.id]
    assert not list(dataset_model_dir(app_paths, task.dataset_id).glob("*"))
    assert not list((app_paths.state / "datasets" / "derived").glob("*.parquet"))
    assert not list(app_paths.temp.glob(f"ml-finalize-{task.id}-*"))
    with storage.session_factory() as session:
        assert session.exec(select(ArtifactRow)).all() == []
        job = session.exec(select(JobRow)).one()
        assert job.status is JobStatus(expected.value) and job.error_summary == final.error_summary
    assert DatasetService(storage.session_factory, app_paths).list_derived_datasets(task.dataset_id) == []


def test_fit_wins_cancellation_during_its_publication_transaction(
    scheduled_clustering, app_paths, storage, monkeypatch,
) -> None:
    tasks, scheduler, ml, request = scheduled_clustering
    publishing, cancel_update, resume = Event(), Event(), Event()
    complete = tasks._complete_row

    def pause_before_commit(session, row, payload, artifacts):
        result = complete(session, row, payload, artifacts)
        if row.task_type is MLTaskType.FIT:
            publishing.set()
            assert resume.wait(20)
        return result

    def observe_cancel_update(conn, cursor, statement, parameters, context, executemany):
        if current_thread().name.startswith("cancel-ml") and statement.startswith("UPDATE ml_task "):
            cancel_update.set()

    monkeypatch.setattr(tasks, "_complete_row", pause_before_commit)
    event.listen(storage.engine, "before_cursor_execute", observe_cancel_update)
    try:
        task = ml.fit_with_evaluate(request)
        with ThreadPoolExecutor(thread_name_prefix="cancel-ml") as pool:
            try:
                assert publishing.wait(20)
                cancellation = pool.submit(scheduler.request_cancel, JobDomain.ML, task.id)
                assert cancel_update.wait(5)
            finally:
                resume.set()
            cancellation.result(timeout=10)
    finally:
        event.remove(storage.engine, "before_cursor_execute", observe_cancel_update)
    assert scheduler.wait_idle(20)
    final = tasks.get_ml_task(task.id)
    assert final.status is MLTaskStatus.SUCCEEDED
    payload = final.result_payload
    model = ml.get_trained_model_by_ml_task(task.id)
    assert model.id == payload["trained_model_id"] and Path(model.artifact_path).is_file()
    dataset = DatasetService(storage.session_factory, app_paths).get_dataset(payload["result_dataset_id"])
    assert dataset.ml_task_id == task.id and Path(dataset.source_path).is_file()
    assert all(Path(a.absolute_path).is_file() for a in tasks.list_ml_task_artifacts(task.id))
    evaluation_id = parse_trained_model_metadata(model.metadata_payload).evaluation_ml_task_id
    assert tasks.get_ml_task(evaluation_id).status is MLTaskStatus.SUCCEEDED
    assert tasks.run_task(task.id).result_payload == payload
    assert scheduler.wait_idle(20)
    with storage.session_factory() as session:
        jobs = session.exec(select(JobRow)).all()
        assert {job.reference: job.status for job in jobs} == {
            task.id: JobStatus.SUCCEEDED, evaluation_id: JobStatus.SUCCEEDED,
        }


def test_public_cancel_stops_queued_and_legacy_ml_tasks(scheduled_clustering, storage, monkeypatch) -> None:
    tasks, scheduler, ml, request = scheduled_clustering
    entered, resume = Event(), Event()
    worker = tasks._worker_runner.run

    def pause_worker(*args, **kwargs):
        entered.set()
        assert resume.wait(20)
        return worker(*args, **kwargs)

    monkeypatch.setattr(tasks._worker_runner, "run", pause_worker)
    active = ml.fit_with_evaluate(request)
    try:
        assert entered.wait(20)
        queued = ml.fit_with_evaluate(request)
        assert ml.cancel_task(queued.id).status is MLTaskStatus.CANCELLED
        with storage.session_factory() as session:
            job = session.exec(select(JobRow).where(JobRow.reference == queued.id)).one()
            assert job.status is JobStatus.CANCELLED and job.started_at is None
        legacy = tasks.create_ml_task(CreateMLTaskInput(project_id=active.project_id, task_type=MLTaskType.FIT))
        assert ml.cancel_task(legacy.id).status is MLTaskStatus.CANCELLED
        assert ml.cancel_task(active.id).status is MLTaskStatus.CANCELLED
    finally:
        resume.set()
    assert scheduler.wait_idle(20)
    with storage.session_factory() as session:
        jobs = session.exec(select(JobRow)).all()
        assert {job.reference: job.status for job in jobs} == {
            active.id: JobStatus.CANCELLED, queued.id: JobStatus.CANCELLED,
        }


def _assert_published_clustering_evidence(completed_fit, ml, origin, tasks):
    fit_artifacts = tasks.list_ml_task_artifacts(completed_fit.id)
    training_report = next(
        artifact
        for artifact in fit_artifacts
        if artifact.artifact_kind is MLTaskArtifactKind.TRAINING_REPORT
    )
    export_artifact = next(
        artifact
        for artifact in fit_artifacts
        if artifact.artifact_kind is MLTaskArtifactKind.EXPORT_FILE
    )
    assert training_report.ready_to_open is True
    assert training_report.artifact_id
    assert export_artifact.artifact_id
    assert Path(training_report.absolute_path).is_file()

    trained_model = ml.get_trained_model_by_ml_task(completed_fit.id)
    assert trained_model is not None
    evaluation_task_id = _wait_for_evaluation_id(ml, trained_model.id)
    completed_evaluation = _wait_for_terminal(tasks, evaluation_task_id)
    assert completed_evaluation.status is MLTaskStatus.SUCCEEDED, completed_evaluation.error_summary
    assert completed_fit.origin_thread_id == completed_evaluation.origin_thread_id == origin.thread_id
    assert completed_evaluation.agent_explanation == origin.explanation
    evaluation = EvaluateTaskResult.model_validate(completed_evaluation.result_payload)
    assert evaluation.clustering_evaluation is not None
    assert evaluation.clustering_evaluation.quality.cluster_count == 3
    assert evaluation.clustering_evaluation.stability.run_count == 5
    assert evaluation.clustering_evaluation.null_baseline.run_count == 16
    assert evaluation.evaluation is not None
    assert evaluation.baseline_evaluation is not None
    assert evaluation.comparison is not None
    evaluation_report = next(
        artifact
        for artifact in tasks.list_ml_task_artifacts(evaluation_task_id)
        if artifact.artifact_kind is MLTaskArtifactKind.EVALUATION_REPORT
    )
    assert evaluation_report.ready_to_open is True
    assert evaluation_report.artifact_id
    assert Path(evaluation_report.absolute_path).is_file()
    return trained_model


def test_kmeans_service_fit_evaluate_assignment_and_apply_lineage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    assert sha256(TRAIN_PATH.read_bytes()).hexdigest() == TRAIN_SHA256
    assert sha256(APPLY_PATH.read_bytes()).hexdigest() == APPLY_SHA256
    storage, datasets, tasks, ml = _services(monkeypatch, tmp_path)
    training_dataset = _register_dataset(datasets, TRAIN_PATH)
    apply_dataset = _register_dataset(
        datasets,
        APPLY_PATH,
        project_id=training_dataset.project_id,
    )
    training_source_digest = sha256(Path(training_dataset.source_path).read_bytes()).hexdigest()
    apply_source_digest = sha256(Path(apply_dataset.source_path).read_bytes()).hexdigest()

    with storage.session_factory() as session:
        conversation = ConversationThreadRow(title="Customer segments")
        session.add(conversation)
        session.commit()
        origin = ExecutionOrigin(thread_id=conversation.id, explanation="Group customers by purchasing behavior to plan segment-specific campaigns.")
    binding = _binding(ml, training_dataset.id, "clustering.kmeans")
    completed_fit = _fit(
        ml,
        tasks,
        binding_id=binding.id,
        model_key="clustering.kmeans",
        params={"n_clusters": 3, "n_init": 20, "max_iter": 300, "random_state": 42},
        origin=origin,
    )
    fit_payload = completed_fit.result_payload or {}
    assignment_dataset = datasets.get_dataset(fit_payload["result_dataset_id"])
    assert assignment_dataset.derived_from_dataset_id == training_dataset.id
    assert assignment_dataset.ml_task_id == completed_fit.id
    assignment_frame = pl.read_parquet(assignment_dataset.source_path)
    assert assignment_frame.height == 78
    assert assignment_frame.columns[-1] == "cluster_id"
    assert assignment_frame["cluster_id"].n_unique() == 3

    trained_model = _assert_published_clustering_evidence(completed_fit, ml, origin, tasks)

    training_apply = ml.apply(
        ApplyWithFilesInput(
            trained_model_id=trained_model.id,
            input_sources=[
                ApplySourceInput(
                    source_path=training_dataset.source_path,
                    dataset_id=training_dataset.id,
                )
            ],
        )
    )
    completed_training_apply = _wait_for_terminal(tasks, training_apply.id)
    assert completed_training_apply.status is MLTaskStatus.SUCCEEDED, completed_training_apply.error_summary
    training_apply_payload = completed_training_apply.result_payload or {}
    replay_dataset = datasets.get_dataset(training_apply_payload["result_dataset_id"])
    replay_frame = pl.read_parquet(replay_dataset.source_path)
    assert replay_dataset.derived_from_dataset_id == training_dataset.id
    assert replay_frame["cluster_id"].to_list() == assignment_frame["cluster_id"].to_list()

    unseen_apply = ml.apply(
        ApplyWithFilesInput(
            trained_model_id=trained_model.id,
            input_sources=[
                ApplySourceInput(
                    source_path=apply_dataset.source_path,
                    dataset_id=apply_dataset.id,
                )
            ],
        )
    )
    completed_unseen_apply = _wait_for_terminal(tasks, unseen_apply.id)
    assert completed_unseen_apply.status is MLTaskStatus.SUCCEEDED, completed_unseen_apply.error_summary
    unseen_payload = completed_unseen_apply.result_payload or {}
    assert unseen_payload["source_dataset_ids"] == [apply_dataset.id]
    assert unseen_payload["source_artifact_ids"] == []
    unseen_result = datasets.get_dataset(unseen_payload["result_dataset_id"])
    assert unseen_result.derived_from_dataset_id == apply_dataset.id
    unseen_frame = pl.read_parquet(unseen_result.source_path)
    assert unseen_frame.height == 9
    assert unseen_frame.columns[-1] == "cluster_id"
    assert "marketplace" in pl.read_parquet(apply_dataset.source_path)["channel"].to_list()

    assert sha256(Path(training_dataset.source_path).read_bytes()).hexdigest() == training_source_digest
    assert sha256(Path(apply_dataset.source_path).read_bytes()).hexdigest() == apply_source_digest
    assert sha256(TRAIN_PATH.read_bytes()).hexdigest() == TRAIN_SHA256
    assert sha256(APPLY_PATH.read_bytes()).hexdigest() == APPLY_SHA256
    storage.engine.dispose()


def test_dbscan_apply_is_rejected_by_ml_service_admission(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    storage, datasets, tasks, ml = _services(monkeypatch, tmp_path)
    training_dataset = _register_dataset(datasets, TRAIN_PATH)
    binding = _binding(ml, training_dataset.id, "clustering.dbscan")
    completed_fit = _fit(
        ml,
        tasks,
        binding_id=binding.id,
        model_key="clustering.dbscan",
        params={"eps": 1.2, "min_samples": 4},
    )
    trained_model = ml.get_trained_model_by_ml_task(completed_fit.id)
    assert trained_model is not None
    apply_task_ids_before = {
        task.id
        for task in tasks.list_dataset_ml_tasks(training_dataset.id)
        if task.task_type is MLTaskType.APPLY
    }

    with pytest.raises(ValidationError, match="does not support apply"):
        ml.apply(
            ApplyWithFilesInput(
                trained_model_id=trained_model.id,
                input_sources=[
                    ApplySourceInput(
                        source_path=training_dataset.source_path,
                        dataset_id=training_dataset.id,
                    )
                ],
            )
        )

    apply_task_ids_after = {
        task.id
        for task in tasks.list_dataset_ml_tasks(training_dataset.id)
        if task.task_type is MLTaskType.APPLY
    }
    assert apply_task_ids_after == apply_task_ids_before
    storage.engine.dispose()
