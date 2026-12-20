"""模型声明与任务共用的评估策略。创建任务时冻结指标、切分方法和随机种子，评估时沿用该快照。"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel


class EvaluationKind(StrEnum):
    REGRESSION = "regression"
    CLASSIFICATION = "classification"
    RANKING = "ranking"
    SUMMARY = "summary"
    NONE = "none"
    FORECASTING = "forecasting"
    TEXT_CLUSTERING = "text_clustering"
    TOPIC_MODELING = "topic_modeling"
    RETRIEVAL = "retrieval"


class MetricDirection(StrEnum):
    MAX = "max"
    MIN = "min"


class EvaluationPolicySnapshot(BaseModel):
    policy_key: str
    evaluation_kind: EvaluationKind
    primary_metric_name: str
    primary_metric_direction: MetricDirection
    tie_breaker_metrics: list[str]
    split_strategy: str
    test_size: float
    cv_folds: int | None = None
    random_state: int


_POLICIES: dict[EvaluationKind, EvaluationPolicySnapshot] = {
    EvaluationKind.REGRESSION: EvaluationPolicySnapshot(
        policy_key="regression.default.v1",
        evaluation_kind=EvaluationKind.REGRESSION,
        primary_metric_name="r2",
        primary_metric_direction=MetricDirection.MAX,
        tie_breaker_metrics=["rmse", "mae"],
        split_strategy="holdout",
        test_size=0.2,
        cv_folds=5,
        random_state=42,
    ),
    EvaluationKind.CLASSIFICATION: EvaluationPolicySnapshot(
        policy_key="classification.default.v1",
        evaluation_kind=EvaluationKind.CLASSIFICATION,
        primary_metric_name="f1_weighted",
        primary_metric_direction=MetricDirection.MAX,
        tie_breaker_metrics=["accuracy", "precision_weighted", "recall_weighted"],
        split_strategy="stratified_holdout",
        test_size=0.2,
        cv_folds=5,
        random_state=42,
    ),
    EvaluationKind.RANKING: EvaluationPolicySnapshot(
        policy_key="ranking.per_user_positive_holdout.v1",
        evaluation_kind=EvaluationKind.RANKING,
        primary_metric_name="ndcg_at_k",
        primary_metric_direction=MetricDirection.MAX,
        tie_breaker_metrics=["recall_at_k", "hit_rate_at_k", "mrr_at_k"],
        split_strategy="per_user_positive_holdout.v1",
        test_size=0.0,
        cv_folds=None,
        random_state=42,
    ),
    EvaluationKind.NONE: EvaluationPolicySnapshot(
        policy_key="none.default.v1",
        evaluation_kind=EvaluationKind.NONE,
        primary_metric_name="none",
        primary_metric_direction=MetricDirection.MAX,
        tie_breaker_metrics=[],
        split_strategy="none",
        test_size=0.0,
        cv_folds=None,
        random_state=42,
    ),
    EvaluationKind.FORECASTING: EvaluationPolicySnapshot(
        policy_key="forecasting.rolling_origin.v1",
        evaluation_kind=EvaluationKind.FORECASTING,
        primary_metric_name="mae",
        primary_metric_direction=MetricDirection.MIN,
        tie_breaker_metrics=["rmse", "smape", "mase"],
        split_strategy="rolling_origin.v1",
        test_size=0.0,
        cv_folds=3,
        random_state=42,
    ),
    EvaluationKind.TEXT_CLUSTERING: EvaluationPolicySnapshot(
        policy_key="text_clustering.cosine_quality.v1",
        evaluation_kind=EvaluationKind.TEXT_CLUSTERING,
        primary_metric_name="cosine_silhouette",
        primary_metric_direction=MetricDirection.MAX,
        tie_breaker_metrics=["resampling_stability", "minimum_cluster_share"],
        split_strategy="group_resampling.v1",
        test_size=0.0,
        cv_folds=None,
        random_state=42,
    ),
    EvaluationKind.TOPIC_MODELING: EvaluationPolicySnapshot(
        policy_key="topic_modeling.group_holdout.v1",
        evaluation_kind=EvaluationKind.TOPIC_MODELING,
        primary_metric_name="heldout_perplexity",
        primary_metric_direction=MetricDirection.MIN,
        tie_breaker_metrics=["coherence", "topic_diversity", "resampling_stability"],
        split_strategy="group_hash_holdout.v1",
        test_size=0.2,
        cv_folds=None,
        random_state=42,
    ),
    EvaluationKind.RETRIEVAL: EvaluationPolicySnapshot(
        policy_key="retrieval.relevance_or_diagnostic.v1",
        evaluation_kind=EvaluationKind.RETRIEVAL,
        primary_metric_name="ndcg_at_k",
        primary_metric_direction=MetricDirection.MAX,
        tie_breaker_metrics=["recall_at_k", "mrr_at_k"],
        split_strategy="index_self_exclusion.v1",
        test_size=0.0,
        cv_folds=None,
        random_state=42,
    ),
}


def get_default_policy(
    evaluation_kind: EvaluationKind,
    *,
    summary_metric_name: str | None = None,
    group_aware: bool = False,
    model_key: str | None = None,
) -> EvaluationPolicySnapshot:
    if evaluation_kind is EvaluationKind.SUMMARY:
        metric_name = summary_metric_name or "result_count"
        return EvaluationPolicySnapshot(
            policy_key=f"summary.{metric_name}.v1",
            evaluation_kind=EvaluationKind.SUMMARY,
            primary_metric_name=metric_name,
            primary_metric_direction=MetricDirection.MAX,
            tie_breaker_metrics=[],
            split_strategy="none",
            test_size=0.0,
            cv_folds=None,
            random_state=42,
        )
    policy = _POLICIES[evaluation_kind].model_copy(deep=True)
    if model_key == "text.classification.multilingual_logistic_regression_tfidf":
        return policy.model_copy(update={
            "policy_key": "classification.group_cross_validation.v1",
            "split_strategy": "group_kfold.v1", "test_size": 0.0,
        })
    if not group_aware or evaluation_kind in {
        EvaluationKind.FORECASTING,
        EvaluationKind.RANKING,
        EvaluationKind.TEXT_CLUSTERING,
        EvaluationKind.TOPIC_MODELING,
        EvaluationKind.RETRIEVAL,
    }:
        return policy
    if evaluation_kind not in {EvaluationKind.REGRESSION, EvaluationKind.CLASSIFICATION}:
        raise ValueError("Group-aware holdout is supported only for supervised evaluation.")
    return policy.model_copy(
        update={
            "policy_key": f"{evaluation_kind.value}.group_hash_holdout.v2",
            "split_strategy": "group_hash_holdout.v2",
        }
    )
