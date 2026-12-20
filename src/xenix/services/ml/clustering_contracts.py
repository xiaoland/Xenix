"""聚类评估记录。读入历史评估只依赖证据格式和协议版本。"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


STABILITY_PROTOCOL = "subsample_80pct_5seed_ari.v1"
STABILITY_SEEDS = (104729, 130363, 155921, 181081, 205019)
NULL_PROTOCOL = "permuted_labels_preserve_sizes.v1"
NULL_SEEDS = tuple(3109 + index * 7919 for index in range(16))
EVIDENCE_PROTOCOL = "clustering_trustworthiness.v1"


class ClusteringMetricUnavailableReason(StrEnum):
    NO_EVALUATED_ROWS = "no_evaluated_rows"
    FEWER_THAN_TWO_CLUSTERS = "fewer_than_two_clusters"
    CLUSTER_PER_EVALUATED_ROW = "cluster_per_evaluated_row"
    INSUFFICIENT_STABILITY_OVERLAP = "insufficient_stability_overlap"


class ProfileValueSuppressionReason(StrEnum):
    HIGH_CARDINALITY_IDENTIFIER_LIKE = "high_cardinality_identifier_like"


class _Fact(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ClusteringQualityFacts(_Fact):
    silhouette: float | None = None
    calinski_harabasz: float | None = None
    davies_bouldin: float | None = None
    evaluated_row_count: int = Field(ge=0)
    noise_row_count: int = Field(ge=0)
    cluster_count: int = Field(ge=0)
    unavailable_reason: ClusteringMetricUnavailableReason | None = None


class ClusteringStabilityFacts(_Fact):
    protocol: str = STABILITY_PROTOCOL
    sample_fraction: float = Field(gt=0.0, le=1.0)
    seeds: list[int]
    run_count: int = Field(ge=0)
    comparison_count: int = Field(ge=0)
    mean_adjusted_rand_index: float | None = None
    minimum_adjusted_rand_index: float | None = None
    unavailable_reason: ClusteringMetricUnavailableReason | None = None
    digest: str


class ClusteringNullBaselineFacts(_Fact):
    protocol: str = NULL_PROTOCOL
    run_count: int = Field(ge=0)
    median_silhouette: float | None = None
    candidate_margin: float | None = None
    unavailable_reason: ClusteringMetricUnavailableReason | None = None
    digest: str


class ClusterSizeFact(_Fact):
    cluster_id: int
    row_count: int = Field(ge=0)
    proportion: float = Field(ge=0.0, le=1.0)
    is_noise: bool
    minimum_segment_warning: bool


class NumericClusterProfileFact(_Fact):
    feature: str
    non_missing_count: int = Field(ge=0)
    missing_count: int = Field(ge=0)
    median: float | None = None
    q1: float | None = None
    q3: float | None = None


class CategoricalClusterProfileFact(_Fact):
    feature: str
    non_missing_count: int = Field(ge=0)
    missing_count: int = Field(ge=0)
    distinct_count: int = Field(ge=0)
    top_value: str | None = None
    top_value_share: float | None = Field(default=None, ge=0.0, le=1.0)
    value_suppressed: bool = False
    suppression_reason: ProfileValueSuppressionReason | None = None


class ClusterProfileFact(_Fact):
    cluster_id: int
    row_count: int = Field(ge=0)
    numeric: list[NumericClusterProfileFact]
    categorical: list[CategoricalClusterProfileFact]


class ClusterLabelMapEntry(_Fact):
    raw_label: int
    display_label: int
    is_noise: bool


class ClusterLabelMapFacts(_Fact):
    protocol: str = "sorted_raw_labels_noise_minus_one.v1"
    entries: list[ClusterLabelMapEntry]
    digest: str


class ClusteringEvaluationFacts(_Fact):
    protocol: str = EVIDENCE_PROTOCOL
    quality: ClusteringQualityFacts
    stability: ClusteringStabilityFacts
    null_baseline: ClusteringNullBaselineFacts
    sizes: list[ClusterSizeFact]
    profiles: list[ClusterProfileFact]
    label_map: ClusterLabelMapFacts
    assignment_digest: str
    limitations: list[str]
    evidence_digest: str
