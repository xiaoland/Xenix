from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ...exceptions import ValidationError


EVALUATION_PROTOCOL = "recommendation_ranking.v1"
PREPARATION_POLICY = "explicit_rating_mean_duplicates.v1"
LATEST_HOLDOUT_POLICY = "latest_positive_per_user.v1"
HASH_HOLDOUT_POLICY = "deterministic_hash_positive_per_user.v1"
COLLABORATIVE_POLICY = "item_neighborhood_explicit_rating.v1"
POPULARITY_POLICY = "global_popularity_unseen.v1"


class RankingMetricUnavailableReason(StrEnum):
    NO_ELIGIBLE_USERS = "no_eligible_users"
    NO_CANDIDATE_ITEMS = "no_candidate_items"
    FEWER_THAN_TWO_RECOMMENDATIONS = "fewer_than_two_recommendations"


class _Fact(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RecommendationSplitFacts(_Fact):
    schema_version: int = 1
    policy_key: str
    source_dataset_snapshot_digest: str
    eligible_user_count: int = Field(ge=0)
    train_interaction_count: int = Field(ge=0)
    holdout_interaction_count: int = Field(ge=0)
    train_user_count: int = Field(ge=0)
    holdout_user_count: int = Field(ge=0)
    user_overlap_count: int = Field(ge=0)
    train_membership_digest: str
    holdout_membership_digest: str
    shared_truth_digest: str
    evaluation_scope: str = "per_user_positive_holdout"


class RecommendationPreparationFacts(_Fact):
    schema_version: int = 1
    policy_key: str = PREPARATION_POLICY
    source_row_count: int = Field(ge=0)
    admitted_interaction_count: int = Field(ge=0)
    dropped_missing_identity_count: int = Field(ge=0)
    dropped_non_finite_rating_count: int = Field(ge=0)
    collapsed_duplicate_row_count: int = Field(ge=0)
    user_count: int = Field(ge=0)
    item_count: int = Field(ge=0)
    positive_interaction_count: int = Field(ge=0)
    candidate_item_count: int = Field(ge=0)
    min_user_interactions: int = Field(ge=2)
    min_item_interactions: int = Field(ge=1)
    positive_rating_threshold: float
    time_column_present: bool
    preparation_digest: str


class RecommendationRankingMetrics(_Fact):
    policy_key: str
    top_k: int = Field(ge=1, le=50)
    evaluated_user_count: int = Field(ge=0)
    recommendation_count: int = Field(ge=0)
    short_list_user_count: int = Field(ge=0)
    ndcg_at_k: float | None = Field(default=None, ge=0.0, le=1.0)
    recall_at_k: float | None = Field(default=None, ge=0.0, le=1.0)
    hit_rate_at_k: float | None = Field(default=None, ge=0.0, le=1.0)
    mrr_at_k: float | None = Field(default=None, ge=0.0, le=1.0)
    catalog_coverage_at_k: float | None = Field(default=None, ge=0.0, le=1.0)
    mean_novelty_at_k: float | None = Field(default=None, ge=0.0)
    mean_intra_list_diversity_at_k: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
    )
    diversity_unavailable_reason: RankingMetricUnavailableReason | None = None
    seen_item_violation_count: int = Field(ge=0)
    ranking_digest: str


class RecommendationColdStartFacts(_Fact):
    policy_key: str = POPULARITY_POLICY
    known_user_strategy: str = COLLABORATIVE_POLICY
    cold_user_strategy: str = POPULARITY_POLICY
    cold_user_supported: bool = True
    cold_item_supported: bool = False
    limitations: list[str]


class RecommendationEvaluationFacts(_Fact):
    protocol: str = EVALUATION_PROTOCOL
    split: RecommendationSplitFacts
    preparation: RecommendationPreparationFacts
    candidate: RecommendationRankingMetrics
    baseline: RecommendationRankingMetrics
    cold_start: RecommendationColdStartFacts
    evidence_digest: str
    limitations: list[str]


class RecommendationHoldoutInteraction(_Fact):
    user_id: str
    item_id: str
    rating: float
    event_time: str | None = None


class RecommendationEvaluationContext(_Fact):
    context_key: str = "xenix.recommendation_evaluation_context.v1"
    split: RecommendationSplitFacts
    preparation: RecommendationPreparationFacts
    holdout_interactions: list[RecommendationHoldoutInteraction] = Field(min_length=1)


def required_recommendation_role(role_bindings: list[dict[str, Any]], role: str) -> str:
    for binding in role_bindings:
        if binding.get("role") == role and isinstance(binding.get("columns"), list):
            columns = [str(column) for column in binding["columns"]]
            if len(columns) == 1:
                return columns[0]
    raise ValidationError(f"Recommendation model requires exactly one '{role}' column.")
