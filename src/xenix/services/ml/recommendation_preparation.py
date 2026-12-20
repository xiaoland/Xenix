from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from .digests import sha256_json
from .recommendation_contracts import (
    HASH_HOLDOUT_POLICY,
    LATEST_HOLDOUT_POLICY,
    PREPARATION_POLICY,
    RecommendationPreparationFacts,
    RecommendationSplitFacts,
)


@dataclass(frozen=True)
class RecommendationEngineConfig:
    top_k: int
    min_user_interactions: int
    min_item_interactions: int
    positive_rating_threshold: float


@dataclass(frozen=True)
class _PreparedInteractions:
    interactions: pd.DataFrame
    facts_seed: dict[str, Any]


def prepare_explicit_ratings(
    dataframe: pd.DataFrame,
    *,
    user_column: str,
    item_column: str,
    rating_column: str,
    time_column: str | None,
    source_dataset_snapshot_digest: str,
    config: RecommendationEngineConfig,
) -> _PreparedInteractions:
    columns = [user_column, item_column, rating_column]
    if time_column is not None:
        columns.append(time_column)
    missing = [column for column in columns if column not in dataframe.columns]
    if missing:
        raise ValueError(f"Recommendation columns are missing: {', '.join(missing)}.")

    source_row_count = len(dataframe)
    working = dataframe.loc[:, columns].copy()
    normalized_users = working[user_column].map(_normalize_identity)
    normalized_items = working[item_column].map(_normalize_identity)
    missing_identity = normalized_users.isna() | normalized_items.isna()
    numeric_ratings = pd.to_numeric(working[rating_column], errors="coerce")
    non_finite_rating = ~np.isfinite(numeric_ratings.to_numpy(dtype=float, na_value=np.nan))
    admitted_mask = ~missing_identity & ~non_finite_rating
    dropped_missing_identity_count = int(missing_identity.sum())
    dropped_non_finite_rating_count = int((~missing_identity & non_finite_rating).sum())
    working = working.loc[admitted_mask].copy()
    working[user_column] = normalized_users.loc[admitted_mask].astype(str)
    working[item_column] = normalized_items.loc[admitted_mask].astype(str)
    working[rating_column] = numeric_ratings.loc[admitted_mask].astype(float)
    if working.empty:
        raise ValueError("Recommendation training requires valid explicit ratings.")

    if time_column is not None:
        parsed_time = pd.to_datetime(
            working[time_column],
            format="mixed",
            errors="coerce",
            utc=True,
        )
        if parsed_time.isna().any():
            raise ValueError(
                "The declared recommendation time column contains missing or invalid timestamps."
            )
        working[time_column] = parsed_time

    group_columns = [user_column, item_column]
    deduplicated_count = int(working.groupby(group_columns, sort=False).ngroups)
    collapsed_duplicate_row_count = len(working) - deduplicated_count
    aggregations: dict[str, Any] = {rating_column: "mean"}
    if time_column is not None:
        aggregations[time_column] = "max"
    working = working.groupby(group_columns, as_index=False, sort=True).agg(aggregations)
    working = working.sort_values(group_columns, kind="stable").reset_index(drop=True)
    if int((working[rating_column] >= config.positive_rating_threshold).sum()) == 0:
        raise ValueError("No rating meets the configured positive-rating threshold.")

    return _PreparedInteractions(
        interactions=working,
        facts_seed={
            "source_row_count": source_row_count,
            "dropped_missing_identity_count": dropped_missing_identity_count,
            "dropped_non_finite_rating_count": dropped_non_finite_rating_count,
            "collapsed_duplicate_row_count": collapsed_duplicate_row_count,
            "source_dataset_snapshot_digest": source_dataset_snapshot_digest,
            "user_column": user_column,
            "item_column": item_column,
            "rating_column": rating_column,
        },
    )


def split_positive_holdout(
    interactions: pd.DataFrame,
    *,
    time_column: str | None,
    source_dataset_snapshot_digest: str,
    config: RecommendationEngineConfig,
) -> tuple[pd.DataFrame, pd.DataFrame, RecommendationSplitFacts]:
    user_column, item_column, rating_column = interactions.columns[:3]
    provisional_indices = _provisional_holdouts(interactions, time_column, source_dataset_snapshot_digest, config)
    if not provisional_indices:
        raise ValueError("Recommendation evaluation requires at least one eligible user holdout.")
    provisional_train = interactions.drop(index=provisional_indices)
    provisional_support = provisional_train.groupby(item_column)[user_column].nunique()
    catalog = {
        str(item)
        for item, support in provisional_support.items()
        if int(support) >= config.min_item_interactions
    }
    holdout_indices = [
        index
        for index in provisional_indices
        if str(interactions.at[index, item_column]) in catalog
    ]
    if not holdout_indices:
        raise ValueError(
            "Recommendation evaluation has no held-out positive item in the training-side catalog."
        )
    train = interactions.drop(index=holdout_indices).reset_index(drop=True)
    holdout = interactions.loc[holdout_indices].sort_values(user_column).reset_index(drop=True)
    facts = _build_split_facts(
        train,
        holdout,
        columns=(user_column, item_column, rating_column, time_column),
        policy_key=LATEST_HOLDOUT_POLICY if time_column is not None else HASH_HOLDOUT_POLICY,
        source_dataset_snapshot_digest=source_dataset_snapshot_digest,
        top_k=config.top_k,
    )
    return train, holdout, facts


def _provisional_holdouts(
    interactions: pd.DataFrame,
    time_column: str | None,
    source_dataset_snapshot_digest: str,
    config: RecommendationEngineConfig,
) -> list[int]:
    user_column, item_column, rating_column = interactions.columns[:3]
    provisional_indices: list[int] = []
    for user, user_frame in interactions.groupby(user_column, sort=True):
        if len(user_frame) < config.min_user_interactions:
            continue
        positive = user_frame.loc[
            user_frame[rating_column] >= config.positive_rating_threshold
        ]
        if positive.empty:
            continue
        candidates = positive
        if time_column is not None:
            latest_time = positive[time_column].max()
            candidates = positive.loc[positive[time_column] == latest_time]
        selected = min(
            candidates.index,
            key=lambda index: _holdout_hash(
                source_dataset_snapshot_digest,
                str(user),
                str(interactions.at[index, item_column]),
            ),
        )
        provisional_indices.append(int(selected))
    return provisional_indices


def _build_split_facts(
    train: pd.DataFrame,
    holdout: pd.DataFrame,
    *,
    columns: tuple[str, str, str, str | None],
    policy_key: str,
    source_dataset_snapshot_digest: str,
    top_k: int,
) -> RecommendationSplitFacts:
    user_column, item_column, rating_column, time_column = columns
    eligible_users = set(holdout[user_column].astype(str))
    train_users = set(train[user_column].astype(str))
    train_digest = _interaction_digest(
        train,
        user_column,
        item_column,
        rating_column,
        time_column,
    )
    holdout_digest = _interaction_digest(
        holdout,
        user_column,
        item_column,
        rating_column,
        time_column,
    )
    return RecommendationSplitFacts(
        policy_key=policy_key,
        source_dataset_snapshot_digest=source_dataset_snapshot_digest,
        eligible_user_count=len(eligible_users),
        train_interaction_count=len(train),
        holdout_interaction_count=len(holdout),
        train_user_count=len(train_users),
        holdout_user_count=len(eligible_users),
        user_overlap_count=len(eligible_users & train_users),
        train_membership_digest=train_digest,
        holdout_membership_digest=holdout_digest,
        shared_truth_digest=_digest(
            {
                "train": train_digest,
                "holdout": holdout_digest,
                "top_k": top_k,
            }
        ),
    )


def _finalize_preparation_facts(
    seed: dict[str, Any],
    *,
    interactions: pd.DataFrame,
    candidate_item_count: int,
    config: RecommendationEngineConfig,
    time_column_present: bool,
) -> RecommendationPreparationFacts:
    user_column = str(seed["user_column"])
    item_column = str(seed["item_column"])
    rating_column = str(seed["rating_column"])
    payload = {
        "policy_key": PREPARATION_POLICY,
        "source_dataset_snapshot_digest": seed["source_dataset_snapshot_digest"],
        "interaction_digest": _interaction_digest(
            interactions,
            user_column,
            item_column,
            rating_column,
            interactions.columns[3] if time_column_present else None,
        ),
        "config": {
            "min_user_interactions": config.min_user_interactions,
            "min_item_interactions": config.min_item_interactions,
            "positive_rating_threshold": config.positive_rating_threshold,
        },
    }
    return RecommendationPreparationFacts(
        source_row_count=int(seed["source_row_count"]),
        admitted_interaction_count=len(interactions),
        dropped_missing_identity_count=int(seed["dropped_missing_identity_count"]),
        dropped_non_finite_rating_count=int(seed["dropped_non_finite_rating_count"]),
        collapsed_duplicate_row_count=int(seed["collapsed_duplicate_row_count"]),
        user_count=int(interactions[user_column].nunique()),
        item_count=int(interactions[item_column].nunique()),
        positive_interaction_count=int(
            (interactions[rating_column] >= config.positive_rating_threshold).sum()
        ),
        candidate_item_count=candidate_item_count,
        min_user_interactions=config.min_user_interactions,
        min_item_interactions=config.min_item_interactions,
        positive_rating_threshold=config.positive_rating_threshold,
        time_column_present=time_column_present,
        preparation_digest=_digest(payload),
    )


def _interaction_digest(
    dataframe: pd.DataFrame,
    user_column: str,
    item_column: str,
    rating_column: str,
    time_column: str | None,
) -> str:
    values = []
    ordered = dataframe.sort_values([user_column, item_column], kind="stable")
    for row in ordered.to_dict(orient="records"):
        value: dict[str, Any] = {
            "user": str(row[user_column]),
            "item": str(row[item_column]),
            "rating": float(row[rating_column]).hex(),
        }
        if time_column is not None:
            value["time"] = pd.Timestamp(row[time_column]).isoformat()
        values.append(value)
    return _digest(values)


def _normalize_identity(value: Any) -> str | None:
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    normalized = str(value).strip()
    return normalized or None


def _holdout_hash(source_digest: str, user: str, item: str) -> str:
    return sha256_json([source_digest, user, item])


def _digest(payload: Any) -> str:
    return sha256_json(payload, default=str)
