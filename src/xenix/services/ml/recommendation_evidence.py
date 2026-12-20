from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from .digests import sha256_json
from .recommendation_contracts import (
    COLLABORATIVE_POLICY as COLLABORATIVE_POLICY,
    EVALUATION_PROTOCOL as EVALUATION_PROTOCOL,
    HASH_HOLDOUT_POLICY as HASH_HOLDOUT_POLICY,
    LATEST_HOLDOUT_POLICY as LATEST_HOLDOUT_POLICY,
    POPULARITY_POLICY as POPULARITY_POLICY,
    PREPARATION_POLICY as PREPARATION_POLICY,
    RankingMetricUnavailableReason as RankingMetricUnavailableReason,
    RecommendationColdStartFacts as RecommendationColdStartFacts,
    RecommendationEvaluationContext as RecommendationEvaluationContext,
    RecommendationEvaluationFacts as RecommendationEvaluationFacts,
    RecommendationHoldoutInteraction as RecommendationHoldoutInteraction,
    RecommendationPreparationFacts as RecommendationPreparationFacts,
    RecommendationRankingMetrics as RecommendationRankingMetrics,
    RecommendationSplitFacts as RecommendationSplitFacts,
)
from .recommendation_preparation import (
    RecommendationEngineConfig as RecommendationEngineConfig,
    _build_split_facts,
    _finalize_preparation_facts,
    _normalize_identity,
    prepare_explicit_ratings as prepare_explicit_ratings,
    split_positive_holdout as split_positive_holdout,
)
from .recommendation_ranking import _item_pair, evaluate_rankings as evaluate_rankings


@dataclass
class RetainedRecommendationAnalyzer:
    user_column: str
    item_column: str
    rating_column: str
    time_column: str | None
    config: RecommendationEngineConfig
    interactions: pd.DataFrame
    candidate_items: tuple[str, ...]
    popularity_order: tuple[str, ...]
    popularity_scores: dict[str, float]
    item_support: dict[str, int]
    user_seen: dict[str, frozenset[str]]
    user_ratings: dict[str, dict[str, float]]
    item_similarity: dict[tuple[str, str], float]

    def recommend_users(self, users: list[Any]) -> pd.DataFrame:
        rows: list[dict[str, Any]] = []
        for raw_user in users:
            user = _normalize_identity(raw_user)
            if user is None:
                continue
            rows.extend(self._recommend_user(user))
        return pd.DataFrame(
            rows,
            columns=["user_id", "rank", "recommended_item", "score", "strategy"],
        )

    def _recommend_user(self, user: str) -> list[dict[str, Any]]:
        seen = self.user_seen.get(user, frozenset())
        is_cold = user not in self.user_seen
        personalized: list[tuple[str, float, int]] = []
        if not is_cold:
            ratings = self.user_ratings[user]
            for candidate in self.candidate_items:
                if candidate in seen:
                    continue
                numerator = 0.0
                denominator = 0.0
                for seen_item, rating in ratings.items():
                    similarity = self.item_similarity.get(
                        _item_pair(candidate, seen_item),
                        0.0,
                    )
                    if similarity <= 0.0:
                        continue
                    numerator += similarity * rating
                    denominator += abs(similarity)
                if denominator > 0.0:
                    personalized.append(
                        (
                            candidate,
                            numerator / denominator,
                            self.item_support[candidate],
                        )
                    )
        if not personalized:
            strategy = "popularity_cold_start" if is_cold else "popularity_fallback"
            ranked = [
                (
                    item,
                    self.popularity_scores[item],
                    strategy,
                )
                for item in self.popularity_order
                if item not in seen
            ]
        else:
            personalized.sort(key=lambda value: (-value[1], -value[2], value[0]))
            ranked = [
                (item, score, "personalized_collaborative")
                for item, score, _support in personalized
            ]
            scored_items = {item for item, _score, _strategy in ranked}
            ranked.extend(
                (
                    item,
                    self.popularity_scores[item],
                    "popularity_fallback",
                )
                for item in self.popularity_order
                if item not in seen and item not in scored_items
            )
        return [
            {
                "user_id": user,
                "rank": rank,
                "recommended_item": item,
                "score": float(score),
                "strategy": strategy,
            }
            for rank, (item, score, strategy) in enumerate(
                ranked[: self.config.top_k],
                start=1,
            )
        ]


@dataclass(frozen=True)
class RecommendationFitEvidence:
    evaluation_analyzer: RetainedRecommendationAnalyzer
    final_analyzer: RetainedRecommendationAnalyzer
    full_recommendations: pd.DataFrame
    evaluation_context: RecommendationEvaluationContext
    facts: RecommendationEvaluationFacts


def fit_recommendation_engine(
    dataframe: pd.DataFrame,
    *,
    user_column: str,
    item_column: str,
    rating_column: str,
    time_column: str | None,
    source_dataset_snapshot_digest: str,
    config: RecommendationEngineConfig,
) -> RecommendationFitEvidence:
    prepared = prepare_explicit_ratings(
        dataframe,
        user_column=user_column,
        item_column=item_column,
        rating_column=rating_column,
        time_column=time_column,
        source_dataset_snapshot_digest=source_dataset_snapshot_digest,
        config=config,
    )
    train, holdout, split = split_positive_holdout(
        prepared.interactions,
        time_column=time_column,
        source_dataset_snapshot_digest=source_dataset_snapshot_digest,
        config=config,
    )
    evaluation_analyzer = build_retained_analyzer(
        train,
        user_column=user_column,
        item_column=item_column,
        rating_column=rating_column,
        time_column=time_column,
        config=config,
    )
    preparation = _finalize_preparation_facts(
        prepared.facts_seed,
        interactions=prepared.interactions,
        candidate_item_count=len(evaluation_analyzer.candidate_items),
        config=config,
        time_column_present=time_column is not None,
    )
    context = RecommendationEvaluationContext(
        split=split,
        preparation=preparation,
        holdout_interactions=[
            RecommendationHoldoutInteraction(
                user_id=str(row[user_column]),
                item_id=str(row[item_column]),
                rating=float(row[rating_column]),
                event_time=(
                    pd.Timestamp(row[time_column]).isoformat()
                    if time_column is not None
                    else None
                ),
            )
            for row in holdout.to_dict(orient="records")
        ],
    )
    facts = recompute_recommendation_evaluation(evaluation_analyzer, context)
    final_analyzer = build_retained_analyzer(
        prepared.interactions,
        user_column=user_column,
        item_column=item_column,
        rating_column=rating_column,
        time_column=time_column,
        config=config,
    )
    full_recommendations = final_analyzer.recommend_users(sorted(final_analyzer.user_seen))
    return RecommendationFitEvidence(
        evaluation_analyzer=evaluation_analyzer,
        final_analyzer=final_analyzer,
        full_recommendations=full_recommendations,
        evaluation_context=context,
        facts=facts,
    )


def recompute_recommendation_evaluation(
    analyzer: RetainedRecommendationAnalyzer,
    context: RecommendationEvaluationContext,
) -> RecommendationEvaluationFacts:
    holdout = _holdout_frame(analyzer, context)
    recomputed_split = _build_split_facts(
        analyzer.interactions,
        holdout,
        columns=(analyzer.user_column, analyzer.item_column, analyzer.rating_column, analyzer.time_column),
        policy_key=context.split.policy_key,
        source_dataset_snapshot_digest=context.split.source_dataset_snapshot_digest,
        top_k=analyzer.config.top_k,
    )
    if recomputed_split != context.split:
        raise ValueError(
            "Recommendation evaluation context does not match the retained evaluation analyzer."
        )
    if context.preparation.candidate_item_count != len(analyzer.candidate_items):
        raise ValueError(
            "Recommendation preparation facts do not match the retained candidate catalog."
        )
    truth = {
        str(row[analyzer.user_column]): {str(row[analyzer.item_column])}
        for row in holdout.to_dict(orient="records")
    }
    evaluation_users = sorted(truth)
    candidate_metrics = evaluate_rankings(
        analyzer.recommend_users(evaluation_users),
        truth=truth,
        analyzer=analyzer,
        policy_key=COLLABORATIVE_POLICY,
        top_k=analyzer.config.top_k,
    )
    baseline_metrics = evaluate_rankings(
        popularity_recommendations(
            analyzer,
            evaluation_users,
            top_k=analyzer.config.top_k,
        ),
        truth=truth,
        analyzer=analyzer,
        policy_key=POPULARITY_POLICY,
        top_k=analyzer.config.top_k,
    )
    cold_start = RecommendationColdStartFacts(
        limitations=[
            "Cold users receive deterministic popularity recommendations.",
            "Items absent from the retained training catalog cannot be recommended.",
            "Offline ranking evidence does not establish online causal uplift.",
        ]
    )
    limitations = [
        "Evaluation uses one admitted positive held-out item per eligible user.",
        "User and item values remain in local result datasets and are absent from evaluation facts.",
        "Offline ranking quality does not establish online causal uplift.",
    ]
    evidence_payload = {
        "protocol": EVALUATION_PROTOCOL,
        "split": recomputed_split.model_dump(mode="json"),
        "preparation": context.preparation.model_dump(mode="json"),
        "candidate": candidate_metrics.model_dump(mode="json"),
        "baseline": baseline_metrics.model_dump(mode="json"),
        "cold_start": cold_start.model_dump(mode="json"),
        "limitations": limitations,
    }
    return RecommendationEvaluationFacts(
        split=recomputed_split,
        preparation=context.preparation,
        candidate=candidate_metrics,
        baseline=baseline_metrics,
        cold_start=cold_start,
        evidence_digest=_digest(evidence_payload),
        limitations=limitations,
    )


def _holdout_frame(
    analyzer: RetainedRecommendationAnalyzer,
    context: RecommendationEvaluationContext,
) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for interaction in context.holdout_interactions:
        row: dict[str, Any] = {
            analyzer.user_column: interaction.user_id,
            analyzer.item_column: interaction.item_id,
            analyzer.rating_column: interaction.rating,
        }
        if analyzer.time_column is not None:
            if interaction.event_time is None:
                raise ValueError("Timed recommendation holdout is missing an event timestamp.")
            row[analyzer.time_column] = pd.Timestamp(interaction.event_time)
        elif interaction.event_time is not None:
            raise ValueError("Untimed recommendation holdout unexpectedly contains an event timestamp.")
        rows.append(row)
    return pd.DataFrame(rows)


def build_retained_analyzer(
    interactions: pd.DataFrame,
    *,
    user_column: str,
    item_column: str,
    rating_column: str,
    time_column: str | None,
    config: RecommendationEngineConfig,
) -> RetainedRecommendationAnalyzer:
    support_series = interactions.groupby(item_column)[user_column].nunique()
    item_support = {str(item): int(support) for item, support in support_series.items()}
    candidate_items = tuple(
        sorted(
            item
            for item, support in item_support.items()
            if support >= config.min_item_interactions
        )
    )
    if not candidate_items:
        raise ValueError("No item meets the configured recommendation support threshold.")
    candidate_set = set(candidate_items)
    candidate_frame = interactions.loc[interactions[item_column].isin(candidate_set)]
    mean_ratings = candidate_frame.groupby(item_column)[rating_column].mean().to_dict()
    maximum_support = max(item_support[item] for item in candidate_items)
    popularity_scores = {
        item: float(item_support[item] / maximum_support) for item in candidate_items
    }
    popularity_order = tuple(
        sorted(
            candidate_items,
            key=lambda item: (
                -item_support[item],
                -float(mean_ratings[item]),
                item,
            ),
        )
    )
    user_seen = {
        str(user): frozenset(str(item) for item in frame[item_column])
        for user, frame in interactions.groupby(user_column, sort=True)
    }
    user_ratings = {
        str(user): {
            str(row[item_column]): float(row[rating_column])
            for row in frame.to_dict(orient="records")
        }
        for user, frame in interactions.groupby(user_column, sort=True)
    }
    item_similarity = _build_item_similarity(
        interactions,
        user_column=user_column,
        item_column=item_column,
        rating_column=rating_column,
        candidate_items=candidate_items,
    )
    return RetainedRecommendationAnalyzer(
        user_column=user_column,
        item_column=item_column,
        rating_column=rating_column,
        time_column=time_column,
        config=config,
        interactions=interactions.copy(),
        candidate_items=candidate_items,
        popularity_order=popularity_order,
        popularity_scores=popularity_scores,
        item_support=item_support,
        user_seen=user_seen,
        user_ratings=user_ratings,
        item_similarity=item_similarity,
    )


def popularity_recommendations(
    analyzer: RetainedRecommendationAnalyzer,
    users: list[str],
    *,
    top_k: int,
) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for user in users:
        seen = analyzer.user_seen.get(user, frozenset())
        ranked = [item for item in analyzer.popularity_order if item not in seen][:top_k]
        rows.extend(
            {
                "user_id": user,
                "rank": rank,
                "recommended_item": item,
                "score": analyzer.popularity_scores[item],
                "strategy": "popularity_baseline",
            }
            for rank, item in enumerate(ranked, start=1)
        )
    return pd.DataFrame(
        rows,
        columns=["user_id", "rank", "recommended_item", "score", "strategy"],
    )


def _build_item_similarity(
    interactions: pd.DataFrame,
    *,
    user_column: str,
    item_column: str,
    rating_column: str,
    candidate_items: tuple[str, ...],
) -> dict[tuple[str, str], float]:
    pivot = interactions.pivot_table(
        index=user_column,
        columns=item_column,
        values=rating_column,
        aggfunc="mean",
    )
    centered = pivot.sub(pivot.mean(axis=1), axis=0)
    similarity: dict[tuple[str, str], float] = {}
    for left_index, left in enumerate(candidate_items):
        if left not in centered.columns:
            continue
        left_values = centered[left]
        for right in candidate_items[left_index + 1 :]:
            if right not in centered.columns:
                continue
            right_values = centered[right]
            common = left_values.notna() & right_values.notna()
            common_count = int(common.sum())
            if common_count < 2:
                value = 0.0
            else:
                left_common = left_values[common].to_numpy(dtype=float)
                right_common = right_values[common].to_numpy(dtype=float)
                denominator = float(np.linalg.norm(left_common) * np.linalg.norm(right_common))
                cosine = float(np.dot(left_common, right_common) / denominator) if denominator else 0.0
                value = max(0.0, cosine) * (common_count / (common_count + 5.0))
            similarity[_item_pair(left, right)] = value
    return similarity


def _digest(payload: Any) -> str:
    return sha256_json(payload, default=str)
