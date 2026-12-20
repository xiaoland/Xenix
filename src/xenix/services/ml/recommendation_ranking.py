from __future__ import annotations

import math
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

from .digests import sha256_json
from .recommendation_contracts import RankingMetricUnavailableReason, RecommendationRankingMetrics

if TYPE_CHECKING:
    from .recommendation_evidence import RetainedRecommendationAnalyzer


def evaluate_rankings(
    rankings: pd.DataFrame,
    *,
    truth: dict[str, set[str]],
    analyzer: RetainedRecommendationAnalyzer,
    policy_key: str,
    top_k: int,
) -> RecommendationRankingMetrics:
    by_user = {
        str(user): frame.sort_values("rank", kind="stable")
        for user, frame in rankings.groupby("user_id", sort=True)
    }
    ndcg_values: list[float] = []
    recall_values: list[float] = []
    hit_values: list[float] = []
    reciprocal_ranks: list[float] = []
    recommended_items: set[str] = set()
    novelty_values: list[float] = []
    diversity_values: list[float] = []
    seen_violations = 0
    short_lists = 0
    total_users = max(1, len(analyzer.user_seen))
    for user in sorted(truth):
        frame = by_user.get(user)
        items = (
            [str(value) for value in frame["recommended_item"].tolist()[:top_k]]
            if frame is not None
            else []
        )
        if len(items) < top_k:
            short_lists += 1
        ndcg, recall, hit, reciprocal_rank = _user_relevance(items, truth[user], top_k)
        ndcg_values.append(ndcg)
        recall_values.append(recall)
        hit_values.append(hit)
        reciprocal_ranks.append(reciprocal_rank)
        seen = analyzer.user_seen.get(user, frozenset())
        seen_violations += sum(item in seen for item in items)
        recommended_items.update(items)
        novelty_values.extend(
            -math.log2(max(1, analyzer.item_support[item]) / total_users)
            for item in items
        )
        if len(items) >= 2:
            distances = [
                1.0 - max(0.0, min(1.0, analyzer.item_similarity.get(_item_pair(left, right), 0.0)))
                for left_index, left in enumerate(items)
                for right in items[left_index + 1 :]
            ]
            if distances:
                diversity_values.append(float(np.mean(distances)))

    evaluated_user_count = len(truth)
    unavailable = (
        RankingMetricUnavailableReason.NO_ELIGIBLE_USERS
        if evaluated_user_count == 0
        else None
    )
    diversity_reason = (
        None
        if diversity_values
        else RankingMetricUnavailableReason.FEWER_THAN_TWO_RECOMMENDATIONS
    )
    return RecommendationRankingMetrics(
        policy_key=policy_key,
        top_k=top_k,
        evaluated_user_count=evaluated_user_count,
        recommendation_count=len(rankings),
        short_list_user_count=short_lists,
        ndcg_at_k=(float(np.mean(ndcg_values)) if unavailable is None else None),
        recall_at_k=(float(np.mean(recall_values)) if unavailable is None else None),
        hit_rate_at_k=(float(np.mean(hit_values)) if unavailable is None else None),
        mrr_at_k=(float(np.mean(reciprocal_ranks)) if unavailable is None else None),
        catalog_coverage_at_k=(
            len(recommended_items) / len(analyzer.candidate_items)
            if analyzer.candidate_items
            else None
        ),
        mean_novelty_at_k=(float(np.mean(novelty_values)) if novelty_values else None),
        mean_intra_list_diversity_at_k=(
            float(np.mean(diversity_values)) if diversity_values else None
        ),
        diversity_unavailable_reason=diversity_reason,
        seen_item_violation_count=seen_violations,
        ranking_digest=_ranking_digest(rankings),
    )


def _user_relevance(items: list[str], relevant: set[str], top_k: int) -> tuple[float, float, float, float]:
    hit_positions = [index + 1 for index, item in enumerate(items) if item in relevant]
    hit_count = len(hit_positions)
    hit_rate = float(bool(hit_count))
    recall = hit_count / len(relevant)
    reciprocal_rank = 1.0 / min(hit_positions) if hit_positions else 0.0
    dcg = sum(1.0 / math.log2(position + 1) for position in hit_positions)
    ideal_hits = min(len(relevant), top_k)
    ideal_dcg = sum(1.0 / math.log2(position + 1) for position in range(1, ideal_hits + 1))
    ndcg = dcg / ideal_dcg if ideal_dcg else 0.0
    return ndcg, recall, hit_rate, reciprocal_rank


def _ranking_digest(rankings: pd.DataFrame) -> str:
    if rankings.empty:
        return sha256_json([], default=str)
    ordered = rankings.sort_values(["user_id", "rank"], kind="stable")
    return sha256_json(
        [
            {
                "user": str(row["user_id"]),
                "rank": int(row["rank"]),
                "item": str(row["recommended_item"]),
                "strategy": str(row["strategy"]),
                "score": float(row["score"]).hex(),
            }
            for row in ordered.to_dict(orient="records")
        ],
        default=str,
    )


def _item_pair(left: str, right: str) -> tuple[str, str]:
    return (left, right) if left < right else (right, left)
