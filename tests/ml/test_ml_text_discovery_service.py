from __future__ import annotations
from tests.support.paths import FIXTURES_ROOT

import hashlib
import json
import math
from collections import Counter
from pathlib import Path
from typing import Any

import pandas as pd
import pytest


from xenix.exceptions import ValidationError
from xenix.services.ml_service import (
    CreateColumnBindingInput,
    FitWithEvaluateInput,
)

from .text_discovery_lifecycle import (
    CompletedLifecycle,
    open_discovery_runtime,
    register_discovery_dataset,
    run_discovery_lifecycle,
    sha256_file,
)
from .text_retrieval_oracle import json_digest, retrieval_diagnostics_oracle, retrieval_ranking_oracle


pytestmark = pytest.mark.slow


FIXTURE_ROOT = FIXTURES_ROOT / "ml_text_discovery"
DISCOVERY_PATH = FIXTURE_ROOT / "bilingual_discovery_corpus_v1.csv"
RETRIEVAL_PATH = FIXTURE_ROOT / "bilingual_retrieval_twin_v1.csv"
APPLY_PATH = FIXTURE_ROOT / "bilingual_discovery_apply_v1.csv"

_ACTIVE_CLUSTER_KEY = "text.clustering.multilingual_kmeans_tfidf"
_ACTIVE_TOPIC_KEY = "text.topic_modeling.multilingual_lda"
_ACTIVE_RETRIEVAL_KEY = "text.similarity.multilingual_tfidf_cosine"
_COMMON_PARAMS = {
    "preparation_profile": "multilingual_business_v1",
    "phrase_mode": "unigram_bigram",
    "max_features": 5000,
    "custom_dictionary_dataset_ids": [],
    "stopword_dataset_ids": [],
}
_MODEL_CASES = (
    (
        _ACTIVE_CLUSTER_KEY,
        DISCOVERY_PATH,
        [
            {"role": "text", "columns": ["text"]},
            {"role": "group", "columns": ["business_group"]},
        ],
        {**_COMMON_PARAMS, "n_clusters": 3, "displayed_term_count": 6},
    ),
    (
        _ACTIVE_TOPIC_KEY,
        DISCOVERY_PATH,
        [
            {"role": "text", "columns": ["text"]},
            {"role": "group", "columns": ["business_group"]},
        ],
        {**_COMMON_PARAMS, "topic_count": 3, "displayed_term_count": 6},
    ),
    (
        _ACTIVE_RETRIEVAL_KEY,
        RETRIEVAL_PATH,
        [
            {"role": "text", "columns": ["text"]},
            {"role": "document_id", "columns": ["document_id"]},
            {"role": "relevance_group", "columns": ["relevance_group"]},
        ],
        {**_COMMON_PARAMS, "top_k": 5, "minimum_similarity": 0.0},
    ),
)


def _canonical_prediction_digest(values: list[int | None]) -> str:
    canonical = [
        {"type": "null", "value": None}
        if value is None
        else {"type": "int", "value": int(value)}
        for value in values
    ]
    payload = json.dumps(canonical, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _assert_fact_privacy(*facts: Any) -> None:
    serialized = json.dumps(facts, ensure_ascii=False, sort_keys=True, default=str)
    for forbidden in (
        "absolute_path",
        "source_path",
        "artifact_path",
        "svc-doc-",
        "svc-biz-",
        "svc-query-",
        "rel-01",
        "rel-02",
        "rel-03",
        ".example",
        "@example.com",
    ):
        assert forbidden not in serialized


def _assert_input_columns_preserved(output: pd.DataFrame, source: pd.DataFrame) -> None:
    # CSV export/finalization represents an empty string as Parquet null. Compare
    # the public tabular value semantics while keeping every non-empty byte exact.
    for column in source.columns:
        assert output[column].fillna("").astype(str).tolist() == (
            source[column].fillna("").astype(str).tolist()
        )


@pytest.mark.parametrize(
    ("model_key", "training_fixture", "role_bindings", "params"),
    _MODEL_CASES,
    ids=("clustering", "topic", "retrieval-with-truth"),
)
def test_active_text_discovery_real_lifecycles_are_recomputable_and_public(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    model_key: str,
    training_fixture: Path,
    role_bindings: list[dict[str, Any]],
    params: dict[str, Any],
) -> None:
    runtime = open_discovery_runtime(monkeypatch, tmp_path)
    try:
        completed = run_discovery_lifecycle(
            runtime,
            model_key=model_key,
            training_fixture=training_fixture,
            apply_fixture=APPLY_PATH,
            role_bindings=role_bindings,
            params=params,
        )
        assert completed.fit_result.model_key == model_key
        assert completed.fit_result.params == params
        assert completed.evaluation.model_key == model_key
        assert completed.evaluation.baseline_evaluation is None
        assert completed.evaluation.comparison is None

        if model_key == _ACTIVE_CLUSTER_KEY:
            _assert_cluster_lifecycle(completed)
        elif model_key == _ACTIVE_TOPIC_KEY:
            _assert_topic_lifecycle(completed)
        else:
            _assert_retrieval_lifecycle(completed, relevance_truth=True)

        for path, digest in completed.registered_source_digests.items():
            assert sha256_file(path) == digest
    finally:
        runtime.storage.engine.dispose()


def _assert_cluster_lifecycle(completed: CompletedLifecycle) -> None:
    source = pd.read_parquet(completed.training_dataset.source_path)
    assert completed.fit_frame.columns.tolist() == [*source.columns, "cluster_label"]
    _assert_input_columns_preserved(completed.fit_frame, source)
    eligible_mask = source["text"].fillna("").astype(str).str.strip().ne("")
    labels = [int(value) for value in completed.fit_frame.loc[eligible_mask, "cluster_label"]]
    facts = completed.fit_result.text_clustering_evaluation
    evaluated = completed.evaluation.text_clustering_evaluation
    assert facts is not None and evaluated is not None
    assert facts.model_dump(mode="json") == evaluated.model_dump(mode="json")
    assert facts.quality.assignment_digest == _canonical_prediction_digest(labels)

    counts = Counter(labels)
    expected_sizes = {
        label: (count, count / len(labels))
        for label, count in sorted(counts.items())
    }
    assert {
        item.cluster_label: (item.row_count, item.share)
        for item in facts.sizes
    } == expected_sizes
    assert facts.quality.realized_cluster_count == len(counts)
    assert facts.quality.minimum_cluster_share == pytest.approx(
        min(counts.values()) / len(labels)
    )
    assert facts.quality.maximum_cluster_share == pytest.approx(
        max(counts.values()) / len(labels)
    )
    assert facts.quality.degenerate_cluster_count == sum(
        count < 2 or count / len(labels) < 0.02 for count in counts.values()
    )
    assert facts.isolation.partition_group_overlap_count == 0
    assert facts.stability.resample_group_overlap_count == 0
    assert facts.stability.successful_run_count + facts.stability.failed_run_count == 5
    assert completed.evaluation.evaluation is not None
    assert completed.evaluation.evaluation.primary_metric_name == "cosine_silhouette"
    assert completed.evaluation.evaluation.primary_metric_value == pytest.approx(
        facts.quality.cosine_silhouette
    )
    assert completed.evaluation.evaluation.details["assignment_digest"] == (
        facts.quality.assignment_digest
    )

    apply_source = pd.read_parquet(completed.apply_dataset.source_path)
    assert completed.apply_frame.columns.tolist() == [*apply_source.columns, "cluster_label"]
    _assert_input_columns_preserved(completed.apply_frame, apply_source)
    apply_labels = [
        None if pd.isna(value) else int(value)
        for value in completed.apply_frame["cluster_label"].tolist()
    ]
    apply_facts = completed.apply_payload["text_clustering_apply_facts"]
    assert apply_facts["assigned_row_count"] == sum(value is not None for value in apply_labels)
    assert apply_facts["unassigned_row_count"] == sum(value is None for value in apply_labels)
    assert apply_facts["assignment_digest"] == _canonical_prediction_digest(apply_labels)
    assert apply_facts["stable_label_mapping_digest"] == (
        facts.stability.stable_label_mapping_digest
    )
    assert evaluated.stability.stable_label_mapping_digest == (
        facts.stability.stable_label_mapping_digest
    )
    assert completed.apply_payload["row_count"] == len(apply_source.index)
    assert completed.apply_payload["prediction_column_name"] == "cluster_label"
    _assert_fact_privacy(
        facts.model_dump(mode="json"),
        evaluated.model_dump(mode="json"),
        apply_facts,
    )


def _topic_profile_identity_digest(facts: Any) -> str:
    return json_digest(
        [
            {
                "topic_label": profile.topic_label,
                "terms": [term.term for term in profile.top_terms],
            }
            for profile in facts.profiles
        ]
    )


def _assert_topic_output(
    output: pd.DataFrame,
    source: pd.DataFrame,
    *,
    topic_count: int,
) -> None:
    topic_columns = [f"topic_{index}_share" for index in range(1, topic_count + 1)]
    assert output.columns.tolist() == [
        *source.columns,
        "dominant_topic",
        "topic_score",
        *topic_columns,
    ]
    _assert_input_columns_preserved(output, source)
    eligible_mask = source["text"].fillna("").astype(str).str.strip().ne("")
    for position in output.index[eligible_mask]:
        shares = [float(output.at[position, column]) for column in topic_columns]
        dominant = int(output.at[position, "dominant_topic"])
        assert sum(shares) == pytest.approx(1.0)
        assert dominant == max(range(1, topic_count + 1), key=lambda label: shares[label - 1])
        assert float(output.at[position, "topic_score"]) == pytest.approx(max(shares))
    assert output.loc[~eligible_mask, ["dominant_topic", "topic_score", *topic_columns]].isna().all().all()


def _assert_topic_lifecycle(completed: CompletedLifecycle) -> None:
    facts = completed.fit_result.text_topic_evaluation
    evaluated = completed.evaluation.text_topic_evaluation
    assert facts is not None and evaluated is not None
    assert facts.model_dump(mode="json") == evaluated.model_dump(mode="json")
    assert facts.topic_label_identity_digest == _topic_profile_identity_digest(facts)
    assert evaluated.topic_label_identity_digest == facts.topic_label_identity_digest
    assert facts.split.group_overlap_count == 0
    assert facts.isolation.partition_group_overlap_count == 0
    assert facts.split.train_row_count + facts.split.holdout_row_count == (
        facts.split.eligible_row_count
    )
    assert facts.quality.train_document_count == facts.split.train_row_count
    assert facts.quality.heldout_document_count == facts.split.holdout_row_count
    assert sum(item.dominant_document_count for item in facts.prevalence) == (
        facts.split.holdout_row_count
    )
    assert sum(item.mean_prevalence for item in facts.prevalence) == pytest.approx(1.0)
    assert facts.quality.heldout_perplexity > 0.0
    assert math.isfinite(facts.quality.heldout_perplexity)
    assert -1.0 <= facts.quality.mean_coherence <= 1.0
    assert 0.0 <= facts.quality.term_diversity <= 1.0
    assert facts.stability.successful_run_count + facts.stability.failed_run_count == 5
    assert completed.evaluation.evaluation is not None
    assert completed.evaluation.evaluation.primary_metric_name == "heldout_perplexity"
    assert completed.evaluation.evaluation.primary_metric_value == pytest.approx(
        facts.quality.heldout_perplexity
    )
    assert completed.evaluation.evaluation.details == {
        "dominant_topic_digest": facts.quality.dominant_topic_digest,
        "topic_label_identity_digest": facts.topic_label_identity_digest,
    }

    training_source = pd.read_parquet(completed.training_dataset.source_path)
    _assert_topic_output(completed.fit_frame, training_source, topic_count=3)
    apply_source = pd.read_parquet(completed.apply_dataset.source_path)
    _assert_topic_output(completed.apply_frame, apply_source, topic_count=3)
    apply_facts = completed.apply_payload["text_topic_apply_facts"]
    assert apply_facts["assigned_row_count"] == 5
    assert apply_facts["unassigned_row_count"] == 2
    assert apply_facts["topic_label_identity_digest"] == facts.topic_label_identity_digest
    assert completed.apply_payload["row_count"] == len(apply_source.index)
    assert completed.apply_payload["prediction_column_name"] == "dominant_topic"
    _assert_fact_privacy(
        facts.model_dump(mode="json"),
        evaluated.model_dump(mode="json"),
        apply_facts,
    )


def _assert_retrieval_lifecycle(
    completed: CompletedLifecycle,
    *,
    relevance_truth: bool,
) -> None:
    fixed_columns = [
        "query_document_id",
        "query_text",
        "matched_document_id",
        "matched_text",
        "rank",
        "similarity",
    ]
    assert completed.fit_frame.columns.tolist() == fixed_columns
    facts = completed.fit_result.text_retrieval_evaluation
    evaluated = completed.evaluation.text_retrieval_evaluation
    assert facts is not None and evaluated is not None
    assert facts.model_dump(mode="json") == evaluated.model_dump(mode="json")
    training_source = pd.read_parquet(completed.training_dataset.source_path)
    diagnostics = retrieval_diagnostics_oracle(
        completed.fit_frame,
        training_source,
        query_position_column="query_document_id",
    )
    for key, value in diagnostics.items():
        assert getattr(facts.diagnostics, key) == value
    assert facts.diagnostics.requested_top_k == 5

    raw_text_by_id = dict(
        zip(training_source["document_id"], training_source["text"], strict=True)
    )
    assert all(
        row["query_text"] == raw_text_by_id[row["query_document_id"]]
        and row["matched_text"] == raw_text_by_id[row["matched_document_id"]]
        for row in completed.fit_frame.to_dict(orient="records")
    )
    if relevance_truth:
        assert facts.mode == "relevance_evaluated"
        assert facts.ranking is not None
        ranking = retrieval_ranking_oracle(
            completed.fit_frame,
            training_source,
            top_k=5,
        )
        assert facts.ranking.evaluated_query_count == ranking["evaluated_query_count"]
        assert facts.ranking.recall_at_k == pytest.approx(ranking["recall_at_k"])
        assert facts.ranking.mrr_at_k == pytest.approx(ranking["mrr_at_k"])
        assert facts.ranking.ndcg_at_k == pytest.approx(ranking["ndcg_at_k"])
        assert completed.evaluation.evaluation is not None
        assert completed.evaluation.evaluation.primary_metric_name == "ndcg_at_k"
        assert completed.evaluation.evaluation.primary_metric_value == pytest.approx(
            ranking["ndcg_at_k"]
        )
    else:
        assert facts.mode == "index_diagnostic"
        assert facts.ranking is None
        assert completed.evaluation.evaluation is None

    apply_source = pd.read_parquet(completed.apply_dataset.source_path)
    assert completed.apply_frame.columns.tolist() == [
        *apply_source.columns,
        "source_file",
        "input_row_number",
        "matched_document_id",
        "matched_text",
        "rank",
        "similarity",
    ]
    assert set(completed.apply_frame["source_file"]) == {
        Path(completed.apply_dataset.source_path).name
    }
    assert all("/" not in value and "\\" not in value for value in completed.apply_frame["source_file"])
    for match in completed.apply_frame.itertuples(index=False):
        query = apply_source.iloc[match.input_row_number - 1]
        assert pd.notna(query["text"]) and str(query["text"]).strip()
        assert match.document_id == query["document_id"]
        assert match.document_id != match.matched_document_id
    apply_diagnostics = retrieval_diagnostics_oracle(
        completed.apply_frame,
        training_source,
        query_position_column="input_row_number",
        apply_input_count=len(apply_source),
    )
    apply_facts = completed.apply_payload["text_retrieval_apply_facts"]
    for key, value in apply_diagnostics.items():
        assert apply_facts["diagnostics"][key] == value
    assert apply_facts["diagnostics"]["requested_top_k"] == 5
    assert completed.apply_payload["prediction_column_name"] == "matched_document_id"
    _assert_fact_privacy(
        facts.model_dump(mode="json"),
        evaluated.model_dump(mode="json"),
        apply_facts,
    )


def test_retrieval_without_admitted_truth_publishes_only_index_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    indexed = pd.read_csv(DISCOVERY_PATH).iloc[:3]
    queries = tmp_path / "queries.csv"
    pd.DataFrame({
        "document_id": indexed["document_id"],
        "text": ["", indexed["text"].iloc[2], indexed["text"].iloc[1]],
    }).to_csv(queries, index=False)
    runtime = open_discovery_runtime(monkeypatch, tmp_path)
    try:
        completed = run_discovery_lifecycle(
            runtime,
            model_key=_ACTIVE_RETRIEVAL_KEY,
            training_fixture=DISCOVERY_PATH,
            apply_fixture=queries,
            role_bindings=[
                {"role": "text", "columns": ["text"]},
                {"role": "document_id", "columns": ["document_id"]},
            ],
            params={**_COMMON_PARAMS, "top_k": 5, "minimum_similarity": 0.0},
        )
        _assert_retrieval_lifecycle(completed, relevance_truth=False)
        top_hits = completed.apply_frame.loc[completed.apply_frame["rank"] == 1]
        assert list(zip(top_hits["input_row_number"], top_hits["matched_document_id"], strict=True)) == [
            (2, indexed["document_id"].iloc[2]), (3, indexed["document_id"].iloc[1])
        ]
        assert completed.apply_payload["text_retrieval_apply_facts"]["diagnostics"]["self_match_violation_count"] == 0
    finally:
        runtime.storage.engine.dispose()


def test_exact_retrieval_rejects_more_than_two_thousand_source_rows_before_dispatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    oversized_source = tmp_path / "oversized_retrieval.csv"
    oversized_source.write_text(
        "document_id,text\n"
        + "".join(
            f"boundary-{index},small boundary text {index}；边界文本 {index}\n"
            for index in range(2001)
        ),
        encoding="utf-8",
    )
    runtime = open_discovery_runtime(monkeypatch, tmp_path)
    try:
        dataset = register_discovery_dataset(runtime.datasets, oversized_source)
        binding = runtime.ml.create_column_binding(
            CreateColumnBindingInput(
                dataset_id=dataset.id,
                model_key=_ACTIVE_RETRIEVAL_KEY,
                role_bindings=[
                    {"role": "text", "columns": ["text"]},
                    {"role": "document_id", "columns": ["document_id"]},
                ],
            )
        )
        with pytest.raises(
            ValidationError,
            match=r"supports at most 2,000 source rows in v1",
        ):
            runtime.ml.fit_with_evaluate(
                FitWithEvaluateInput(
                    binding_id=binding.id,
                    model_key=_ACTIVE_RETRIEVAL_KEY,
                    params={**_COMMON_PARAMS, "top_k": 5, "minimum_similarity": 0.0},
                )
            )
        assert runtime.ml.list_dataset_tasks(dataset.id) == []
    finally:
        runtime.storage.engine.dispose()
