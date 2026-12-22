from __future__ import annotations
from tests.support.paths import FIXTURES_ROOT

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from time import monotonic, sleep
from typing import Any

import pandas as pd
import pytest


from xenix.config import ensure_app_dirs, get_app_paths
from xenix.services.artifact_service import ArtifactService, build_artifact_uri
from xenix.services.dataset_service import DatasetService, RegisterDatasetInput
from xenix.services.ml.contracts import EvaluateTaskResult
from xenix.services.ml.types import EvaluationKind
from xenix.services.ml_service import (
    ApplySourceInput,
    ApplyWithFilesInput,
    CreateColumnBindingInput,
    FitWithEvaluateInput,
    MLService,
)
from xenix.services.ml_task_service import MLTaskService
from xenix.services.storage import StorageBootstrapService
from xenix.services.storage.models import (
    DatasetColumnBindingRow,
    DatasetRow,
    MLTaskArtifactKind,
    MLTaskStatus,
    TrainedModelRow,
)
from xenix.services.ml.trained_model_metadata import parse_trained_model_metadata

from .recommendation_oracle import (
    PARAMS,
    EvaluationOracle,
    assert_metric_facts,
    assert_ranking_frame,
    build_evaluation_oracle,
    dataset_snapshot_digest,
    recommend,
)


pytestmark = pytest.mark.slow


FIXTURES = FIXTURES_ROOT / "ml_recommendation"
TIMED_HISTORY = FIXTURES / "explicit_ratings_with_time_v1.csv"
HASH_HISTORY = FIXTURES / "explicit_ratings_without_time_v1.csv"
APPLY_USERS = FIXTURES / "apply_users_v1.csv"
ACTIVE_MODEL_KEY = "recommendation.collaborative_top_k"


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
class _Runtime:
    paths: Any
    storage: Any
    datasets: DatasetService
    tasks: MLTaskService
    ml: MLService
    artifacts: ArtifactService



@dataclass(frozen=True)
class _RankingHistory:
    path: Path
    time_column: str | None
    policy: str


@dataclass(frozen=True)
class _FittedRanking:
    fit_task_id: int
    fit_payload: dict[str, Any]
    trained_model: TrainedModelRow
    evaluation_task_id: str
    evaluation: EvaluateTaskResult


def _runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Runtime:
    monkeypatch.setenv("XENIX_APP_HOME", str(tmp_path / "xenix-home"))
    paths = ensure_app_dirs(get_app_paths())
    storage = StorageBootstrapService().initialize(paths)
    datasets = DatasetService(storage.session_factory, paths)
    tasks = MLTaskService(
        storage.session_factory,
        paths,
        worker_runner=_InlineWorkerRunner(),
    )
    return _Runtime(
        paths=paths,
        storage=storage,
        datasets=datasets,
        tasks=tasks,
        ml=MLService(paths, storage.session_factory, datasets, tasks),
        artifacts=ArtifactService(storage.session_factory),
    )


def _wait_for_terminal(tasks: MLTaskService, task_id: str, *, timeout: float = 30.0):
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
    timeout: float = 30.0,
) -> str:
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        model = ml.get_trained_model(trained_model_id)
        metadata = parse_trained_model_metadata(
            model.metadata_payload if model is not None else None
        )
        if metadata is not None and metadata.evaluation_ml_task_id:
            return metadata.evaluation_ml_task_id
        sleep(0.02)
    raise AssertionError("Recommendation analyzer did not receive an evaluation-task reference")


def _register(
    datasets: DatasetService,
    source: Path,
    *,
    project_id: str | None = None,
):
    return datasets.register_dataset(
        RegisterDatasetInput(
            source_path=str(source.resolve()),
            project_id=project_id,
            name=source.stem,
        )
    )



def _assert_ranking_apply_lineage(
    runtime: _Runtime,
    training_dataset: DatasetRow,
    apply_dataset: DatasetRow,
    trained_model: TrainedModelRow,
    oracle: EvaluationOracle,
) -> None:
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
    assert apply_payload["source_dataset_ids"] == [apply_dataset.id]
    assert apply_payload["source_artifact_ids"] == []
    result_dataset = runtime.datasets.get_dataset(apply_payload["result_dataset_id"])
    assert result_dataset.derived_from_dataset_id == apply_dataset.id
    assert result_dataset.ml_task_id == apply_task.id
    apply_frame = pd.read_parquet(result_dataset.source_path)
    assert apply_frame.columns.tolist() == [
        "source_file",
        "input_row_number",
        "user_id",
        "rank",
        "recommended_item",
        "score",
        "strategy",
    ]
    expected_apply = recommend(
        oracle.final_analyzer,
        pd.read_csv(APPLY_USERS)["user_id"].astype(str).tolist(),
    )
    assert_ranking_frame(apply_frame, expected_apply)
    assert set(apply_frame.loc[apply_frame["user_id"] == "u01", "strategy"]) == {
        "personalized_collaborative"
    }
    assert set(apply_frame.loc[apply_frame["user_id"] == "u09", "strategy"]) == {
        "popularity_fallback"
    }
    assert set(apply_frame.loc[apply_frame["user_id"] == "u99", "strategy"]) == {
        "popularity_cold_start"
    }
    known_seen = oracle.final_analyzer.user_seen["u01"]
    known_items = set(
        apply_frame.loc[apply_frame["user_id"] == "u01", "recommended_item"]
    )
    assert known_items.isdisjoint(known_seen)
    assert "item_i" not in set(apply_frame["recommended_item"])

    apply_artifact = next(
        artifact
        for artifact in runtime.tasks.list_ml_task_artifacts(apply_task.id)
        if artifact.artifact_kind is MLTaskArtifactKind.APPLY_RESULT
    )
    assert apply_artifact.ready_to_open is True
    assert apply_artifact.artifact_id
    resolved_apply = runtime.artifacts.resolve_uri(
        build_artifact_uri(apply_artifact.artifact_id)
    )
    assert resolved_apply.exists is True
    assert resolved_apply.metadata_payload["training_dataset_id"] == training_dataset.id
    assert resolved_apply.metadata_payload["source_dataset_ids"] == [apply_dataset.id]
    assert resolved_apply.metadata_payload["result_dataset_id"] == result_dataset.id


def _assert_published_ranking_model(
    runtime: _Runtime,
    training_dataset: DatasetRow,
    ranking: _FittedRanking,
    oracle: EvaluationOracle,
) -> None:
    fit_dataset = runtime.datasets.get_dataset(ranking.fit_payload["result_dataset_id"])
    assert fit_dataset.derived_from_dataset_id == training_dataset.id
    assert fit_dataset.ml_task_id == ranking.fit_task_id
    fit_frame = pd.read_parquet(fit_dataset.source_path)
    assert fit_frame.columns.tolist() == [
        "user_id",
        "rank",
        "recommended_item",
        "score",
        "strategy",
    ]
    assert_ranking_frame(fit_frame, oracle.full_rankings)
    for user, seen in oracle.final_analyzer.user_seen.items():
        recommended = set(
            fit_frame.loc[fit_frame["user_id"] == user, "recommended_item"].astype(str)
        )
        assert recommended.isdisjoint(seen)
    assert "item_i" not in set(fit_frame["recommended_item"])

    fit_artifacts = runtime.tasks.list_ml_task_artifacts(ranking.fit_task_id)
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
    for artifact in (training_report, export_artifact):
        assert artifact.ready_to_open is True
        assert artifact.artifact_id
        resolved = runtime.artifacts.resolve_uri(build_artifact_uri(artifact.artifact_id))
        assert resolved.exists is True

    evaluation_report = next(
        artifact
        for artifact in runtime.tasks.list_ml_task_artifacts(ranking.evaluation_task_id)
        if artifact.artifact_kind is MLTaskArtifactKind.EVALUATION_REPORT
    )
    assert evaluation_report.ready_to_open is True
    assert evaluation_report.artifact_id
    assert runtime.artifacts.resolve_uri(
        build_artifact_uri(evaluation_report.artifact_id)
    ).exists is True

    refreshed_model = runtime.ml.get_trained_model(ranking.trained_model.id)
    assert refreshed_model is not None
    metadata = parse_trained_model_metadata(refreshed_model.metadata_payload)
    assert metadata is not None
    assert metadata.model_family == "recommendation"
    assert metadata.model_task_kind == "recommender"
    assert metadata.evaluation_kind == "ranking"
    assert metadata.supports_evaluation is True
    assert metadata.supports_apply is True
    assert metadata.apply_mode == "rows"
    assert metadata.training_params == PARAMS
    assert metadata.evaluation_model_training_scope == (
        "per_user_holdout_training_interactions"
    )
    assert metadata.apply_model_training_scope == "all_admitted_interactions"
    assert metadata.evaluation_ml_task_id == ranking.evaluation_task_id
    assert metadata.evaluation_facts_authority == "ml_task_result"


def _assert_reproducible_ranking_evidence(
    history: _RankingHistory,
    expected_snapshot_digest: str,
    ranking: _FittedRanking,
) -> EvaluationOracle:
    evaluation = ranking.evaluation
    facts = evaluation.recommendation_evaluation
    assert facts is not None
    assert evaluation.evaluation_kind is EvaluationKind.RANKING
    assert evaluation.evaluation is not None
    assert evaluation.baseline_evaluation is not None
    assert evaluation.comparison is not None
    assert evaluation.comparison.primary_metric_name == "ndcg_at_k"
    assert evaluation.evaluation.primary_metric_name == "ndcg_at_k"
    assert evaluation.baseline_evaluation.primary_metric_name == "ndcg_at_k"

    source_digest = facts.split.source_dataset_snapshot_digest
    assert source_digest == expected_snapshot_digest
    raw_history = pd.read_csv(history.path)
    oracle = build_evaluation_oracle(
        raw_history,
        time_column=history.time_column,
        source_digest=source_digest,
    )
    assert facts.split.policy_key == history.policy
    assert facts.split.eligible_user_count == len(oracle.holdout)
    assert facts.split.train_interaction_count == len(oracle.train)
    assert facts.split.holdout_interaction_count == len(oracle.holdout)
    assert facts.split.train_user_count == oracle.train["user_id"].nunique()
    assert facts.split.holdout_user_count == oracle.holdout["user_id"].nunique()
    assert facts.split.user_overlap_count == facts.split.holdout_user_count
    assert facts.split.train_membership_digest == oracle.train_digest
    assert facts.split.holdout_membership_digest == oracle.holdout_digest
    assert facts.split.shared_truth_digest == oracle.shared_truth_digest

    preparation = facts.preparation
    assert preparation.policy_key == "explicit_rating_mean_duplicates.v1"
    assert preparation.source_row_count == len(raw_history)
    assert preparation.admitted_interaction_count == len(oracle.prepared)
    assert preparation.collapsed_duplicate_row_count == (
        oracle.collapsed_duplicate_row_count
    ) == 1
    assert preparation.dropped_missing_identity_count == 0
    assert preparation.dropped_non_finite_rating_count == 0
    assert preparation.user_count == oracle.prepared["user_id"].nunique()
    assert preparation.item_count == oracle.prepared["item_id"].nunique()
    assert preparation.candidate_item_count == len(
        oracle.evaluation_analyzer.candidate_items
    )
    assert preparation.time_column_present is (history.time_column is not None)
    assert preparation.preparation_digest == oracle.preparation_digest
    assert_metric_facts(facts.candidate, oracle.candidate_metrics)
    assert_metric_facts(facts.baseline, oracle.baseline_metrics)
    assert facts.candidate.seen_item_violation_count == 0
    assert facts.baseline.seen_item_violation_count == 0
    assert evaluation.evaluation.details["ranking_digest"] == facts.candidate.ranking_digest
    assert evaluation.baseline_evaluation.details["ranking_digest"] == facts.baseline.ranking_digest
    assert len(facts.evidence_digest) == 64
    fit_facts = ranking.fit_payload["result_summary"]["recommendation_evaluation"]
    assert fit_facts["evidence_digest"] == facts.evidence_digest
    assert ranking.fit_payload["recommendation_split_facts"] == facts.split.model_dump(
        mode="json"
    )
    assert ranking.fit_payload["recommendation_preparation_facts"] == (
        facts.preparation.model_dump(mode="json")
    )
    serialized_facts = facts.model_dump_json()
    assert "u01" not in serialized_facts
    assert "item_a" not in serialized_facts
    return oracle


def _fit_and_evaluate_ranking(
    runtime: _Runtime,
    binding: DatasetColumnBindingRow,
    history: _RankingHistory,
) -> _FittedRanking:
    fit_task = runtime.ml.fit_with_evaluate(
        FitWithEvaluateInput(
            binding_id=binding.id,
            run_name=f"Recommendation {history.policy}",
            model_key=ACTIVE_MODEL_KEY,
            params=PARAMS,
        )
    )
    completed_fit = _wait_for_terminal(runtime.tasks, fit_task.id)
    assert completed_fit.status is MLTaskStatus.SUCCEEDED, completed_fit.error_summary
    fit_payload = completed_fit.result_payload or {}
    assert fit_payload["training_scopes"] == {
        "evaluation_model": "per_user_holdout_training_interactions",
        "apply_model": "all_admitted_interactions",
    }

    trained_model = runtime.ml.get_trained_model_by_ml_task(fit_task.id)
    assert trained_model is not None
    evaluation_task_id = _wait_for_evaluation_id(runtime.ml, trained_model.id)
    completed_evaluation = _wait_for_terminal(runtime.tasks, evaluation_task_id)
    assert completed_evaluation.status is MLTaskStatus.SUCCEEDED, completed_evaluation.error_summary
    evaluation = EvaluateTaskResult.model_validate(completed_evaluation.result_payload)
    return _FittedRanking(completed_fit.id, fit_payload, trained_model, evaluation_task_id, evaluation)


def _exercise_ranking_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    history: _RankingHistory,
) -> None:
    runtime = _runtime(monkeypatch, tmp_path)
    try:
        training_dataset = _register(runtime.datasets, history.path)
        apply_dataset = _register(
            runtime.datasets,
            APPLY_USERS,
            project_id=training_dataset.project_id,
        )
        training_digest_before = sha256(
            Path(training_dataset.source_path).read_bytes()
        ).hexdigest()
        apply_digest_before = sha256(Path(apply_dataset.source_path).read_bytes()).hexdigest()
        roles = [
            {"role": "user", "columns": ["user_id"]},
            {"role": "item", "columns": ["item_id"]},
            {"role": "rating", "columns": ["rating"]},
        ]
        if history.time_column is not None:
            roles.append({"role": "time", "columns": [history.time_column]})
        binding = runtime.ml.create_column_binding(
            CreateColumnBindingInput(
                dataset_id=training_dataset.id,
                model_key=ACTIVE_MODEL_KEY,
                role_bindings=roles,
            )
        )
        assert binding.dataset_snapshot_payload is not None
        assert binding.dataset_snapshot_payload["source_sha256"] == training_digest_before
        expected_snapshot_digest = dataset_snapshot_digest(
            binding.dataset_snapshot_payload
        )
        ranking = _fit_and_evaluate_ranking(runtime, binding, history)
        oracle = _assert_reproducible_ranking_evidence(history, expected_snapshot_digest, ranking)
        _assert_published_ranking_model(runtime, training_dataset, ranking, oracle)
        _assert_ranking_apply_lineage(runtime, training_dataset, apply_dataset, ranking.trained_model, oracle)

        assert sha256(Path(training_dataset.source_path).read_bytes()).hexdigest() == (
            training_digest_before
        )
        assert sha256(Path(apply_dataset.source_path).read_bytes()).hexdigest() == apply_digest_before
    finally:
        runtime.storage.engine.dispose()


def test_latest_positive_recommendation_lifecycle_and_independent_metrics(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    timed = pd.read_csv(TIMED_HISTORY)
    untimed = pd.read_csv(HASH_HISTORY)
    pd.testing.assert_frame_equal(
        timed.drop(columns="event_time"),
        untimed,
        check_dtype=False,
    )
    _exercise_ranking_lifecycle(
        monkeypatch,
        tmp_path,
        _RankingHistory(TIMED_HISTORY, "event_time", "latest_positive_per_user.v1"),
    )


def test_hash_positive_twin_replays_the_same_public_ranking_contract(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _exercise_ranking_lifecycle(
        monkeypatch,
        tmp_path,
        _RankingHistory(HASH_HISTORY, None, "deterministic_hash_positive_per_user.v1"),
    )
