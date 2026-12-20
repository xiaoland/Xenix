"""Independent ranking expectations for the fixed recommendation history fixtures."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import math
from typing import Any

import numpy as np
import pandas as pd
import pytest


PARAMS = {
    "top_k": 3,
    "min_user_interactions": 4,
    "min_item_interactions": 2,
    "positive_rating_threshold": 4.0,
}


@dataclass(frozen=True)
class _AnalyzerOracle:
    candidate_items: tuple[str, ...]
    popularity_order: tuple[str, ...]
    popularity_scores: dict[str, float]
    item_support: dict[str, int]
    user_seen: dict[str, frozenset[str]]
    user_ratings: dict[str, dict[str, float]]
    similarities: dict[tuple[str, str], float]


@dataclass(frozen=True)
class EvaluationOracle:
    prepared: pd.DataFrame
    train: pd.DataFrame
    holdout: pd.DataFrame
    evaluation_analyzer: _AnalyzerOracle
    final_analyzer: _AnalyzerOracle
    candidate_rankings: pd.DataFrame
    baseline_rankings: pd.DataFrame
    full_rankings: pd.DataFrame
    candidate_metrics: dict[str, Any]
    baseline_metrics: dict[str, Any]
    train_digest: str
    holdout_digest: str
    shared_truth_digest: str
    preparation_digest: str
    collapsed_duplicate_row_count: int



def _digest(payload: Any) -> str:
    return sha256(
        json.dumps(
            payload,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")
    ).hexdigest()


def dataset_snapshot_digest(payload: dict[str, Any]) -> str:
    return _digest(payload)


def _pair(left: str, right: str) -> tuple[str, str]:
    return (left, right) if left < right else (right, left)


def _interaction_digest(frame: pd.DataFrame, *, time_column: str | None) -> str:
    rows: list[dict[str, Any]] = []
    for row in frame.sort_values(["user_id", "item_id"], kind="stable").to_dict(
        orient="records"
    ):
        value: dict[str, Any] = {
            "user": str(row["user_id"]),
            "item": str(row["item_id"]),
            "rating": float(row["rating"]).hex(),
        }
        if time_column is not None:
            value["time"] = pd.Timestamp(row[time_column]).isoformat()
        rows.append(value)
    return _digest(rows)


def _ranking_digest(rankings: pd.DataFrame) -> str:
    ordered = rankings.sort_values(["user_id", "rank"], kind="stable")
    return _digest(
        [
            {
                "user": str(row["user_id"]),
                "rank": int(row["rank"]),
                "item": str(row["recommended_item"]),
                "strategy": str(row["strategy"]),
                "score": float(row["score"]).hex(),
            }
            for row in ordered.to_dict(orient="records")
        ]
    )


def _holdout_hash(source_digest: str, user: str, item: str) -> str:
    return sha256(
        json.dumps(
            [source_digest, user, item],
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _prepare_history(frame: pd.DataFrame, *, time_column: str | None) -> tuple[pd.DataFrame, int]:
    columns = ["user_id", "item_id", "rating"]
    if time_column is not None:
        columns.append(time_column)
    working = frame.loc[:, columns].copy()
    working["user_id"] = working["user_id"].astype("string").str.strip()
    working["item_id"] = working["item_id"].astype("string").str.strip()
    working["rating"] = pd.to_numeric(working["rating"], errors="coerce")
    if time_column is not None:
        working[time_column] = pd.to_datetime(working[time_column], utc=True)
    admitted_row_count = len(working)
    aggregations: dict[str, str] = {"rating": "mean"}
    if time_column is not None:
        aggregations[time_column] = "max"
    prepared = (
        working.groupby(["user_id", "item_id"], as_index=False, sort=True)
        .agg(aggregations)
        .sort_values(["user_id", "item_id"], kind="stable")
        .reset_index(drop=True)
    )
    return prepared, admitted_row_count - len(prepared)


def _split_history(
    prepared: pd.DataFrame,
    *,
    time_column: str | None,
    source_digest: str,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    provisional: list[int] = []
    for user, user_frame in prepared.groupby("user_id", sort=True):
        if len(user_frame) < PARAMS["min_user_interactions"]:
            continue
        positive = user_frame.loc[
            user_frame["rating"] >= PARAMS["positive_rating_threshold"]
        ]
        if positive.empty:
            continue
        if time_column is not None:
            positive = positive.loc[positive[time_column] == positive[time_column].max()]
        selected = min(
            positive.index,
            key=lambda index: _holdout_hash(
                source_digest,
                str(user),
                str(prepared.at[index, "item_id"]),
            ),
        )
        provisional.append(int(selected))

    provisional_train = prepared.drop(index=provisional)
    support = provisional_train.groupby("item_id")["user_id"].nunique()
    candidate_catalog = {
        str(item)
        for item, count in support.items()
        if int(count) >= PARAMS["min_item_interactions"]
    }
    selected_holdouts = [
        index
        for index in provisional
        if str(prepared.at[index, "item_id"]) in candidate_catalog
    ]
    train = prepared.drop(index=selected_holdouts).reset_index(drop=True)
    holdout = (
        prepared.loc[selected_holdouts]
        .sort_values("user_id", kind="stable")
        .reset_index(drop=True)
    )
    return train, holdout


def _build_oracle_analyzer(interactions: pd.DataFrame) -> _AnalyzerOracle:
    support = interactions.groupby("item_id")["user_id"].nunique()
    item_support = {str(item): int(count) for item, count in support.items()}
    candidate_items = tuple(
        sorted(
            item
            for item, count in item_support.items()
            if count >= PARAMS["min_item_interactions"]
        )
    )
    candidate_frame = interactions.loc[interactions["item_id"].isin(candidate_items)]
    means = candidate_frame.groupby("item_id")["rating"].mean().to_dict()
    maximum_support = max(item_support[item] for item in candidate_items)
    popularity_scores = {
        item: float(item_support[item] / maximum_support) for item in candidate_items
    }
    popularity_order = tuple(
        sorted(
            candidate_items,
            key=lambda item: (-item_support[item], -float(means[item]), item),
        )
    )
    user_seen = {
        str(user): frozenset(str(item) for item in group["item_id"])
        for user, group in interactions.groupby("user_id", sort=True)
    }
    user_ratings = {
        str(user): {
            str(row["item_id"]): float(row["rating"])
            for row in group.to_dict(orient="records")
        }
        for user, group in interactions.groupby("user_id", sort=True)
    }
    pivot = interactions.pivot_table(
        index="user_id",
        columns="item_id",
        values="rating",
        aggfunc="mean",
    )
    centered = pivot.sub(pivot.mean(axis=1), axis=0)
    similarities: dict[tuple[str, str], float] = {}
    for left_index, left in enumerate(candidate_items):
        for right in candidate_items[left_index + 1 :]:
            common = centered[left].notna() & centered[right].notna()
            common_count = int(common.sum())
            if common_count < 2:
                similarity = 0.0
            else:
                left_values = centered.loc[common, left].to_numpy(dtype=float)
                right_values = centered.loc[common, right].to_numpy(dtype=float)
                denominator = float(np.linalg.norm(left_values) * np.linalg.norm(right_values))
                cosine = (
                    float(np.dot(left_values, right_values) / denominator)
                    if denominator
                    else 0.0
                )
                similarity = max(0.0, cosine) * (common_count / (common_count + 5.0))
            similarities[_pair(left, right)] = similarity
    return _AnalyzerOracle(
        candidate_items=candidate_items,
        popularity_order=popularity_order,
        popularity_scores=popularity_scores,
        item_support=item_support,
        user_seen=user_seen,
        user_ratings=user_ratings,
        similarities=similarities,
    )


def _rank_user(analyzer: _AnalyzerOracle, user: str, *, baseline: bool) -> list[tuple[str, float, str]]:
    seen = analyzer.user_seen.get(user, frozenset())
    if baseline:
        return _popular_unseen(analyzer, seen, "popularity_baseline")
    if user not in analyzer.user_seen:
        return _popular_unseen(analyzer, seen, "popularity_cold_start")
    personalized = []
    for candidate in analyzer.candidate_items:
        if candidate in seen:
            continue
        score = _neighbor_score(analyzer, candidate, user)
        if score is not None:
            personalized.append((candidate, score, analyzer.item_support[candidate]))
    if not personalized:
        return _popular_unseen(analyzer, seen, "popularity_fallback")
    personalized.sort(key=lambda value: (-value[1], -value[2], value[0]))
    ranked = [(item, score, "personalized_collaborative") for item, score, _support in personalized]
    personalized_items = {item for item, _score, _strategy in ranked}
    ranked.extend(_popular_unseen(analyzer, seen | personalized_items, "popularity_fallback"))
    return ranked


def _neighbor_score(analyzer: _AnalyzerOracle, candidate: str, user: str) -> float | None:
    numerator = 0.0
    denominator = 0.0
    for seen_item, rating in analyzer.user_ratings[user].items():
        similarity = analyzer.similarities.get(_pair(candidate, seen_item), 0.0)
        if similarity > 0.0:
            numerator += similarity * rating
            denominator += abs(similarity)
    return numerator / denominator if denominator else None


def _popular_unseen(
    analyzer: _AnalyzerOracle, seen: frozenset[str], strategy: str
) -> list[tuple[str, float, str]]:
    return [
        (item, analyzer.popularity_scores[item], strategy)
        for item in analyzer.popularity_order
        if item not in seen
    ]


def recommend(
    analyzer: _AnalyzerOracle,
    users: list[str],
    *,
    baseline: bool = False,
) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for user in users:
        ranked = _rank_user(analyzer, user, baseline=baseline)
        for rank, (item, score, strategy) in enumerate(
            ranked[: PARAMS["top_k"]],
            start=1,
        ):
            rows.append(
                {
                    "user_id": user,
                    "rank": rank,
                    "recommended_item": item,
                    "score": float(score),
                    "strategy": strategy,
                }
            )
    return pd.DataFrame(
        rows,
        columns=["user_id", "rank", "recommended_item", "score", "strategy"],
    )


def _ranking_metrics(
    rankings: pd.DataFrame,
    *,
    truth: dict[str, set[str]],
    analyzer: _AnalyzerOracle,
) -> dict[str, Any]:
    grouped = {
        str(user): group.sort_values("rank", kind="stable")
        for user, group in rankings.groupby("user_id", sort=True)
    }
    ndcg: list[float] = []
    recall: list[float] = []
    hit_rate: list[float] = []
    reciprocal_rank: list[float] = []
    recommended_items: set[str] = set()
    novelty: list[float] = []
    diversity: list[float] = []
    seen_violations = 0
    short_lists = 0
    for user in sorted(truth):
        items = grouped[user]["recommended_item"].astype(str).tolist()[: PARAMS["top_k"]]
        if len(items) < PARAMS["top_k"]:
            short_lists += 1
        hits = [position for position, item in enumerate(items, start=1) if item in truth[user]]
        hit_count = len(hits)
        hit_rate.append(float(bool(hits)))
        recall.append(hit_count / len(truth[user]))
        reciprocal_rank.append(1.0 / min(hits) if hits else 0.0)
        dcg = sum(1.0 / math.log2(position + 1) for position in hits)
        ideal_hits = min(len(truth[user]), PARAMS["top_k"])
        ideal_dcg = sum(
            1.0 / math.log2(position + 1)
            for position in range(1, ideal_hits + 1)
        )
        ndcg.append(dcg / ideal_dcg if ideal_dcg else 0.0)
        seen = analyzer.user_seen[user]
        seen_violations += sum(item in seen for item in items)
        recommended_items.update(items)
        novelty.extend(
            -math.log2(analyzer.item_support[item] / len(analyzer.user_seen))
            for item in items
        )
        pair_distances = [
            1.0
            - max(
                0.0,
                min(1.0, analyzer.similarities.get(_pair(left, right), 0.0)),
            )
            for left_index, left in enumerate(items)
            for right in items[left_index + 1 :]
        ]
        if pair_distances:
            diversity.append(float(np.mean(pair_distances)))
    return {
        "evaluated_user_count": len(truth),
        "recommendation_count": len(rankings),
        "short_list_user_count": short_lists,
        "ndcg_at_k": float(np.mean(ndcg)),
        "recall_at_k": float(np.mean(recall)),
        "hit_rate_at_k": float(np.mean(hit_rate)),
        "mrr_at_k": float(np.mean(reciprocal_rank)),
        "catalog_coverage_at_k": len(recommended_items) / len(analyzer.candidate_items),
        "mean_novelty_at_k": float(np.mean(novelty)),
        "mean_intra_list_diversity_at_k": float(np.mean(diversity)),
        "seen_item_violation_count": seen_violations,
        "ranking_digest": _ranking_digest(rankings),
    }


def build_evaluation_oracle(
    frame: pd.DataFrame,
    *,
    time_column: str | None,
    source_digest: str,
) -> EvaluationOracle:
    prepared, collapsed_duplicate_count = _prepare_history(
        frame,
        time_column=time_column,
    )
    train, holdout = _split_history(
        prepared,
        time_column=time_column,
        source_digest=source_digest,
    )
    evaluation_analyzer = _build_oracle_analyzer(train)
    final_analyzer = _build_oracle_analyzer(prepared)
    truth = {
        str(row["user_id"]): {str(row["item_id"])}
        for row in holdout.to_dict(orient="records")
    }
    users = sorted(truth)
    candidate_rankings = recommend(evaluation_analyzer, users)
    baseline_rankings = recommend(evaluation_analyzer, users, baseline=True)
    train_digest = _interaction_digest(train, time_column=time_column)
    holdout_digest = _interaction_digest(holdout, time_column=time_column)
    preparation_payload = {
        "policy_key": "explicit_rating_mean_duplicates.v1",
        "source_dataset_snapshot_digest": source_digest,
        "interaction_digest": _interaction_digest(prepared, time_column=time_column),
        "config": {
            "min_user_interactions": PARAMS["min_user_interactions"],
            "min_item_interactions": PARAMS["min_item_interactions"],
            "positive_rating_threshold": PARAMS["positive_rating_threshold"],
        },
    }
    return EvaluationOracle(
        prepared=prepared,
        train=train,
        holdout=holdout,
        evaluation_analyzer=evaluation_analyzer,
        final_analyzer=final_analyzer,
        candidate_rankings=candidate_rankings,
        baseline_rankings=baseline_rankings,
        full_rankings=recommend(final_analyzer, sorted(final_analyzer.user_seen)),
        candidate_metrics=_ranking_metrics(
            candidate_rankings,
            truth=truth,
            analyzer=evaluation_analyzer,
        ),
        baseline_metrics=_ranking_metrics(
            baseline_rankings,
            truth=truth,
            analyzer=evaluation_analyzer,
        ),
        train_digest=train_digest,
        holdout_digest=holdout_digest,
        shared_truth_digest=_digest(
            {
                "train": train_digest,
                "holdout": holdout_digest,
                "top_k": PARAMS["top_k"],
            }
        ),
        preparation_digest=_digest(preparation_payload),
        collapsed_duplicate_row_count=collapsed_duplicate_count,
    )


def assert_metric_facts(actual: Any, expected: dict[str, Any]) -> None:
    assert actual.top_k == PARAMS["top_k"]
    for field in (
        "evaluated_user_count",
        "recommendation_count",
        "short_list_user_count",
        "seen_item_violation_count",
        "ranking_digest",
    ):
        assert getattr(actual, field) == expected[field]
    for field in (
        "ndcg_at_k",
        "recall_at_k",
        "hit_rate_at_k",
        "mrr_at_k",
        "catalog_coverage_at_k",
        "mean_novelty_at_k",
        "mean_intra_list_diversity_at_k",
    ):
        assert getattr(actual, field) == pytest.approx(expected[field], abs=1e-6)


def assert_ranking_frame(actual: pd.DataFrame, expected: pd.DataFrame) -> None:
    columns = ["user_id", "rank", "recommended_item", "score", "strategy"]
    actual_ordered = actual.loc[:, columns].sort_values(["user_id", "rank"]).reset_index(drop=True)
    expected_ordered = expected.loc[:, columns].sort_values(["user_id", "rank"]).reset_index(drop=True)
    pd.testing.assert_frame_equal(
        actual_ordered.drop(columns="score"),
        expected_ordered.drop(columns="score"),
        check_dtype=False,
    )
    assert actual_ordered["score"].to_numpy() == pytest.approx(
        expected_ordered["score"].to_numpy(),
        abs=1e-12,
    )
    for _user, group in actual_ordered.groupby("user_id", sort=False):
        assert group["rank"].tolist() == list(range(1, len(group) + 1))
        assert group["recommended_item"].is_unique
        assert len(group) <= PARAMS["top_k"]

