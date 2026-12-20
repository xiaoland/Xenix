"""Run text discovery models through isolated storage and record their public outputs."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, sleep
from typing import Any

import pandas as pd
import pytest


from xenix.config import ensure_app_dirs, get_app_paths
from xenix.services.artifact_service import ArtifactService, build_artifact_uri
from xenix.services.dataset_service import DatasetService, RegisterDatasetInput
from xenix.services.ml.contracts import EvaluateTaskResult, FitTaskResult
from xenix.services.ml.types import ApplyMode
from xenix.services.ml_service import (
    ApplySourceInput,
    ApplyWithFilesInput,
    CreateColumnBindingInput,
    FitWithEvaluateInput,
    MLService,
)
from xenix.services.ml_task_service import MLTaskService
from xenix.services.storage import StorageBootstrapService
from xenix.services.storage.models import MLTaskArtifactKind, MLTaskStatus
from xenix.services.ml.trained_model_metadata import parse_trained_model_metadata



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


@dataclass
class DiscoveryRuntime:
    storage: Any
    datasets: DatasetService
    tasks: MLTaskService
    ml: MLService
    artifacts: ArtifactService


@dataclass(frozen=True)
class CompletedLifecycle:
    training_dataset: Any
    apply_dataset: Any
    fit_task: Any
    fit_payload: dict[str, Any]
    fit_result: FitTaskResult
    fit_frame: pd.DataFrame
    trained_model: Any
    evaluation_task_id: str
    evaluation: EvaluateTaskResult
    apply_task: Any
    apply_payload: dict[str, Any]
    apply_frame: pd.DataFrame
    registered_source_digests: dict[Path, str]


def open_discovery_runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> DiscoveryRuntime:
    monkeypatch.setenv("XENIX_APP_HOME", str(tmp_path / "xenix-home"))
    paths = ensure_app_dirs(get_app_paths())
    storage = StorageBootstrapService().initialize(paths)
    datasets = DatasetService(storage.session_factory, paths)
    tasks = MLTaskService(
        storage.session_factory,
        paths,
        worker_runner=_InlineWorkerRunner(),
    )
    return DiscoveryRuntime(
        storage=storage,
        datasets=datasets,
        tasks=tasks,
        ml=MLService(paths, storage.session_factory, datasets, tasks),
        artifacts=ArtifactService(storage.session_factory),
    )


def register_discovery_dataset(
    datasets: DatasetService,
    source: Path,
    *,
    project_id: str | None = None,
) -> Any:
    return datasets.register_dataset(
        RegisterDatasetInput(
            source_path=str(source.resolve()),
            project_id=project_id,
            name=source.stem,
        )
    )


def _wait_for_terminal(
    tasks: MLTaskService,
    task_id: str,
    *,
    timeout: float = 60.0,
) -> Any:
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


def _wait_for_evaluation_id(
    ml: MLService,
    trained_model_id: str,
    *,
    timeout: float = 60.0,
) -> str:
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        trained_model = ml.get_trained_model(trained_model_id)
        metadata = parse_trained_model_metadata(
            trained_model.metadata_payload if trained_model is not None else None
        )
        if metadata is not None and metadata.evaluation_ml_task_id:
            return metadata.evaluation_ml_task_id
        sleep(0.02)
    raise AssertionError("Text discovery model did not receive an evaluation task reference")


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _assert_public_artifact(
    runtime: DiscoveryRuntime,
    task_id: str,
    artifact_kind: MLTaskArtifactKind,
) -> Any:
    artifact = next(
        item
        for item in runtime.tasks.list_ml_task_artifacts(task_id)
        if item.artifact_kind is artifact_kind
    )
    assert artifact.artifact_id
    assert runtime.artifacts.resolve_uri(build_artifact_uri(artifact.artifact_id)).exists is True
    return artifact


def _apply_text_discovery_model(runtime, trained_model, apply_dataset):
    apply_task = runtime.ml.apply(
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
    completed_apply = _wait_for_terminal(runtime.tasks, apply_task.id)
    assert completed_apply.status is MLTaskStatus.SUCCEEDED, completed_apply.error_summary
    apply_payload = completed_apply.result_payload or {}
    apply_dataset_result = runtime.datasets.get_dataset(apply_payload["result_dataset_id"])
    assert apply_dataset_result.derived_from_dataset_id == apply_dataset.id
    assert apply_dataset_result.ml_task_id == apply_task.id
    apply_frame = pd.read_parquet(apply_dataset_result.source_path)
    return apply_task, apply_payload, apply_dataset_result, apply_frame


def run_discovery_lifecycle(
    runtime: DiscoveryRuntime,
    *,
    model_key: str,
    training_fixture: Path,
    apply_fixture: Path,
    role_bindings: list[dict[str, Any]],
    params: dict[str, Any],
) -> CompletedLifecycle:
    training_dataset = register_discovery_dataset(runtime.datasets, training_fixture)
    apply_dataset = register_discovery_dataset(
        runtime.datasets,
        apply_fixture,
        project_id=training_dataset.project_id,
    )
    registered_source_digests = {
        Path(dataset.source_path): sha256_file(Path(dataset.source_path))
        for dataset in (training_dataset, apply_dataset)
    }
    binding = runtime.ml.create_column_binding(
        CreateColumnBindingInput(
            dataset_id=training_dataset.id,
            model_key=model_key,
            role_bindings=role_bindings,
        )
    )
    fit_task = runtime.ml.fit_with_evaluate(
        FitWithEvaluateInput(
            binding_id=binding.id,
            run_name=f"Independent RT-T2 acceptance: {model_key}",
            model_key=model_key,
            params=params,
        )
    )
    completed_fit = _wait_for_terminal(runtime.tasks, fit_task.id)
    assert completed_fit.status is MLTaskStatus.SUCCEEDED, completed_fit.error_summary
    fit_payload = completed_fit.result_payload or {}
    fit_result = FitTaskResult.model_validate(fit_payload)
    fit_dataset = runtime.datasets.get_dataset(fit_payload["result_dataset_id"])
    assert fit_dataset.derived_from_dataset_id == training_dataset.id
    assert fit_dataset.ml_task_id == fit_task.id
    fit_frame = pd.read_parquet(fit_dataset.source_path)

    trained_model = runtime.ml.get_trained_model_by_ml_task(fit_task.id)
    assert trained_model is not None
    assert trained_model.dataset_id == training_dataset.id
    evaluation_task_id = _wait_for_evaluation_id(runtime.ml, trained_model.id)
    completed_evaluation = _wait_for_terminal(runtime.tasks, evaluation_task_id)
    assert completed_evaluation.status is MLTaskStatus.SUCCEEDED, (
        completed_evaluation.error_summary
    )
    evaluation = EvaluateTaskResult.model_validate(completed_evaluation.result_payload)

    apply_task, apply_payload, apply_dataset_result, apply_frame = _apply_text_discovery_model(runtime, trained_model, apply_dataset)


    _assert_public_artifact(runtime, fit_task.id, MLTaskArtifactKind.EXPORT_FILE)
    _assert_public_artifact(runtime, fit_task.id, MLTaskArtifactKind.TRAINING_REPORT)
    _assert_public_artifact(runtime, evaluation_task_id, MLTaskArtifactKind.EVALUATION_REPORT)
    apply_artifact = _assert_public_artifact(
        runtime,
        apply_task.id,
        MLTaskArtifactKind.APPLY_RESULT,
    )
    assert apply_artifact.ready_to_open is True
    resolved_apply = runtime.artifacts.resolve_uri(build_artifact_uri(apply_artifact.artifact_id))
    assert resolved_apply.metadata_payload["training_dataset_id"] == training_dataset.id
    assert resolved_apply.metadata_payload["source_dataset_ids"] == [apply_dataset.id]
    assert resolved_apply.metadata_payload["result_dataset_id"] == apply_dataset_result.id

    metadata = parse_trained_model_metadata(trained_model.metadata_payload)
    assert metadata is not None
    assert metadata.training_params == params
    assert metadata.supports_evaluation is True
    assert metadata.supports_apply is True
    assert metadata.apply_mode == ApplyMode.ROWS.value
    assert all(
        sha256_file(path) == digest
        for path, digest in registered_source_digests.items()
    )
    return CompletedLifecycle(
        training_dataset=training_dataset,
        apply_dataset=apply_dataset,
        fit_task=fit_task,
        fit_payload=fit_payload,
        fit_result=fit_result,
        fit_frame=fit_frame,
        trained_model=trained_model,
        evaluation_task_id=evaluation_task_id,
        evaluation=evaluation,
        apply_task=apply_task,
        apply_payload=apply_payload,
        apply_frame=apply_frame,
        registered_source_digests=registered_source_digests,
    )
