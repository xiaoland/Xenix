from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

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


if TYPE_CHECKING:
    from .contracts import FitTaskRequest


@dataclass(frozen=True)
class RatingColumns:
    """The roles are named throughout preparation, holdout selection, training and evidence replay."""

    user: str
    item: str
    rating: str
    time: str | None = None

    @classmethod
    def from_request(cls, request: FitTaskRequest) -> RatingColumns:
        return cls(
            user=request.required_column("user"),
            item=request.required_column("item"),
            rating=request.required_column("rating"),
            time=request.optional_column("time"),
        )

    @property
    def names(self) -> list[str]:
        names = [self.user, self.item, self.rating]
        if self.time is not None:
            names.append(self.time)
        return names


@dataclass(frozen=True)
class RecommendationEngineConfig:
    top_k: int
    min_user_interactions: int
    min_item_interactions: int
    positive_rating_threshold: float


@dataclass(frozen=True)
class PreparedRatings:
    """One interaction per user and item, tied to the exact snapshot and policy that admitted it."""

    interactions: pd.DataFrame
    columns: RatingColumns
    config: RecommendationEngineConfig
    source_dataset_snapshot_digest: str
    source_row_count: int
    dropped_missing_identity_count: int
    dropped_non_finite_rating_count: int
    collapsed_duplicate_row_count: int

    def facts(self, *, candidate_item_count: int) -> RecommendationPreparationFacts:
        """The candidate count comes from the training side of the split, never from held-out items."""
        interactions, columns, config = self.interactions, self.columns, self.config
        payload = {
            "policy_key": PREPARATION_POLICY,
            "source_dataset_snapshot_digest": self.source_dataset_snapshot_digest,
            "interaction_digest": _interaction_digest(interactions, columns),
            "config": {
                "min_user_interactions": config.min_user_interactions,
                "min_item_interactions": config.min_item_interactions,
                "positive_rating_threshold": config.positive_rating_threshold,
            },
        }
        return RecommendationPreparationFacts(
            source_row_count=self.source_row_count,
            admitted_interaction_count=len(interactions),
            dropped_missing_identity_count=self.dropped_missing_identity_count,
            dropped_non_finite_rating_count=self.dropped_non_finite_rating_count,
            collapsed_duplicate_row_count=self.collapsed_duplicate_row_count,
            user_count=int(interactions[columns.user].nunique()),
            item_count=int(interactions[columns.item].nunique()),
            positive_interaction_count=int(
                (interactions[columns.rating] >= config.positive_rating_threshold).sum()
            ),
            candidate_item_count=candidate_item_count,
            min_user_interactions=config.min_user_interactions,
            min_item_interactions=config.min_item_interactions,
            positive_rating_threshold=config.positive_rating_threshold,
            time_column_present=columns.time is not None,
            preparation_digest=_digest(payload),
        )


def prepare_explicit_ratings(
    dataframe: pd.DataFrame,
    *,
    columns: RatingColumns,
    source_dataset_snapshot_digest: str,
    config: RecommendationEngineConfig,
) -> PreparedRatings:
    names = columns.names
    missing = [column for column in names if column not in dataframe.columns]
    if missing:
        raise ValueError(f"Recommendation columns are missing: {', '.join(missing)}.")

    working = dataframe.loc[:, names].copy()
    normalized_users = working[columns.user].map(_normalize_identity)
    normalized_items = working[columns.item].map(_normalize_identity)
    missing_identity = normalized_users.isna() | normalized_items.isna()
    numeric_ratings = pd.to_numeric(working[columns.rating], errors="coerce")
    non_finite_rating = ~np.isfinite(numeric_ratings.to_numpy(dtype=float, na_value=np.nan))
    admitted_mask = ~missing_identity & ~non_finite_rating
    dropped_missing_identity_count = int(missing_identity.sum())
    dropped_non_finite_rating_count = int((~missing_identity & non_finite_rating).sum())
    working = working.loc[admitted_mask].copy()
    working[columns.user] = normalized_users.loc[admitted_mask].astype(str)
    working[columns.item] = normalized_items.loc[admitted_mask].astype(str)
    working[columns.rating] = numeric_ratings.loc[admitted_mask].astype(float)
    if working.empty:
        raise ValueError("Recommendation training requires valid explicit ratings.")

    if columns.time is not None:
        parsed_time = pd.to_datetime(
            working[columns.time],
            format="mixed",
            errors="coerce",
            utc=True,
        )
        if parsed_time.isna().any():
            raise ValueError(
                "The declared recommendation time column contains missing or invalid timestamps."
            )
        working[columns.time] = parsed_time

    group_columns = [columns.user, columns.item]
    admitted_count = len(working)
    aggregations = {columns.rating: "mean"}
    if columns.time is not None:
        aggregations[columns.time] = "max"
    working = working.groupby(group_columns, as_index=False, sort=True).agg(aggregations)
    working = working.sort_values(group_columns, kind="stable").reset_index(drop=True)
    if int((working[columns.rating] >= config.positive_rating_threshold).sum()) == 0:
        raise ValueError("No rating meets the configured positive-rating threshold.")

    return PreparedRatings(
        interactions=working,
        columns=columns,
        config=config,
        source_dataset_snapshot_digest=source_dataset_snapshot_digest,
        source_row_count=len(dataframe),
        dropped_missing_identity_count=dropped_missing_identity_count,
        dropped_non_finite_rating_count=dropped_non_finite_rating_count,
        collapsed_duplicate_row_count=admitted_count - len(working),
    )


def split_positive_holdout(
    prepared: PreparedRatings,
) -> tuple[pd.DataFrame, pd.DataFrame, RecommendationSplitFacts]:
    """Hold out at most one positive per eligible user, keeping only training-supported items."""
    interactions, columns, config = prepared.interactions, prepared.columns, prepared.config
    provisional_indices = _provisional_holdouts(prepared)
    if not provisional_indices:
        raise ValueError("Recommendation evaluation requires at least one eligible user holdout.")
    provisional_train = interactions.drop(index=provisional_indices)
    provisional_support = provisional_train.groupby(columns.item)[columns.user].nunique()
    catalog = {
        str(item)
        for item, support in provisional_support.items()
        if int(support) >= config.min_item_interactions
    }
    holdout_indices = [
        index
        for index in provisional_indices
        if str(interactions.at[index, columns.item]) in catalog
    ]
    if not holdout_indices:
        raise ValueError(
            "Recommendation evaluation has no held-out positive item in the training-side catalog."
        )
    train = interactions.drop(index=holdout_indices).reset_index(drop=True)
    holdout = interactions.loc[holdout_indices].sort_values(columns.user).reset_index(drop=True)
    facts = _build_split_facts(
        train,
        holdout,
        columns=columns,
        source_dataset_snapshot_digest=prepared.source_dataset_snapshot_digest,
        top_k=config.top_k,
    )
    return train, holdout, facts


def _provisional_holdouts(prepared: PreparedRatings) -> list[int]:
    interactions, columns, config = prepared.interactions, prepared.columns, prepared.config
    provisional_indices: list[int] = []
    for user, user_frame in interactions.groupby(columns.user, sort=True):
        if len(user_frame) < config.min_user_interactions:
            continue
        positive = user_frame.loc[
            user_frame[columns.rating] >= config.positive_rating_threshold
        ]
        if positive.empty:
            continue
        candidates = positive
        if columns.time is not None:
            latest_time = positive[columns.time].max()
            candidates = positive.loc[positive[columns.time] == latest_time]
        selected = min(
            candidates.index,
            key=lambda index: _holdout_hash(
                prepared.source_dataset_snapshot_digest,
                str(user),
                str(interactions.at[index, columns.item]),
            ),
        )
        provisional_indices.append(int(selected))
    return provisional_indices


def _build_split_facts(
    train: pd.DataFrame,
    holdout: pd.DataFrame,
    *,
    columns: RatingColumns,
    source_dataset_snapshot_digest: str,
    top_k: int,
) -> RecommendationSplitFacts:
    eligible_users = set(holdout[columns.user].astype(str))
    train_users = set(train[columns.user].astype(str))
    train_digest = _interaction_digest(train, columns)
    holdout_digest = _interaction_digest(holdout, columns)
    return RecommendationSplitFacts(
        policy_key=LATEST_HOLDOUT_POLICY if columns.time is not None else HASH_HOLDOUT_POLICY,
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


def _interaction_digest(
    dataframe: pd.DataFrame,
    columns: RatingColumns,
) -> str:
    values = []
    ordered = dataframe.sort_values([columns.user, columns.item], kind="stable")
    for row in ordered.to_dict(orient="records"):
        value: dict[str, str] = {
            "user": str(row[columns.user]),
            "item": str(row[columns.item]),
            "rating": float(row[columns.rating]).hex(),
        }
        if columns.time is not None:
            value["time"] = pd.Timestamp(row[columns.time]).isoformat()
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
