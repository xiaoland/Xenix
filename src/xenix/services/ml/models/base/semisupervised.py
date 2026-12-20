from __future__ import annotations

from abc import abstractmethod
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sklearn.base import BaseEstimator, ClassifierMixin
from sklearn.preprocessing import LabelEncoder

from .....exceptions import ValidationError
from ...contracts import (
    HyperparameterTuningTaskRequest,
    HyperparameterTuningTaskResult,
    SplitFacts,
    TaskRequestBase,
    TrainingTaskRequest,
    _role_columns,
)
from ...preparation import (
    PreparedSupervisedSplit,
    canonicalize_group_series,
    membership_digest,
    prepare_supervised_split,
)
from ...types import ColumnRoleKind, ModelRoleDefinition, ModelRoleSchema
from .supervised import NumericAndCategoricalModelService, TrainingRows


class EncodedSemiSupervisedClassifier(BaseEstimator, ClassifierMixin):
    def fit(self, X: Any, y: Any) -> "EncodedSemiSupervisedClassifier":
        y_values = pd.Series(y).reset_index(drop=True)
        labeled_mask = ~y_values.map(_is_unlabeled_value).to_numpy(dtype=bool)
        labeled_values = y_values[labeled_mask].astype(str)
        if labeled_values.empty:
            raise ValidationError("Semi-supervised classification requires at least one labeled row.")
        if labeled_values.nunique(dropna=False) < 2:
            raise ValidationError("Semi-supervised classification requires at least two labeled classes.")

        self.label_encoder_ = LabelEncoder()
        self.label_encoder_.fit(labeled_values)
        encoded_y = np.full(len(y_values.index), -1, dtype=int)
        encoded_y[labeled_mask] = self.label_encoder_.transform(labeled_values)
        self.classes_ = self.label_encoder_.classes_
        self.estimator_ = self._build_semisupervised_estimator()
        self.estimator_.fit(X, encoded_y)
        return self

    def predict(self, X: Any) -> np.ndarray:
        encoded = np.asarray(self.estimator_.predict(X), dtype=int)
        predictions = np.empty(encoded.shape, dtype=object)
        labeled_mask = encoded >= 0
        if np.any(labeled_mask):
            predictions[labeled_mask] = self.label_encoder_.inverse_transform(encoded[labeled_mask])
        predictions[~labeled_mask] = ""
        return predictions

    def predict_proba(self, X: Any) -> np.ndarray:
        if not hasattr(self.estimator_, "predict_proba"):
            raise AttributeError("The wrapped semi-supervised estimator does not expose predict_proba.")
        return self.estimator_.predict_proba(X)

    @abstractmethod
    def _build_semisupervised_estimator(self) -> Any:
        raise NotImplementedError


class SemiSupervisedClassificationModelService(NumericAndCategoricalModelService):
    family = "Semi-supervised classification"
    requires_target: bool = True
    supports_hyperparameter_tuning: bool = False
    scaler_for_numeric: bool = True
    dense_preprocessing: bool = True
    train_role_schema = ModelRoleSchema(
        roles=[
            ModelRoleDefinition(
                name="feature",
                kind=ColumnRoleKind.MANY_COLUMNS,
                required=True,
                description="Input columns used to train the analyzer.",
            ),
            ModelRoleDefinition(
                name="partial_target",
                kind=ColumnRoleKind.SINGLE_COLUMN,
                required=True,
                description="Outcome column where blank values represent unlabeled rows.",
            ),
            ModelRoleDefinition(
                name="group",
                kind=ColumnRoleKind.SINGLE_COLUMN,
                required=False,
                description=(
                    "Optional business entity whose rows must remain together across evaluation partitions."
                ),
            ),
        ],
        additional_roles=False,
    )

    @classmethod
    def tune(cls, request: HyperparameterTuningTaskRequest, task_dir: Path) -> HyperparameterTuningTaskResult:
        raise ValidationError(f"Model '{cls.key}' does not support hyperparameter tuning.")

    @classmethod
    def _select_xy(cls, dataframe: pd.DataFrame, request: TaskRequestBase) -> tuple[pd.DataFrame, pd.Series]:
        features = _role_columns(request.train_role_bindings, "feature")
        targets = _role_columns(request.train_role_bindings, "partial_target")
        if len(targets) != 1:
            raise ValidationError("Semi-supervised classification requires exactly one partial_target column.")
        return dataframe.loc[:, features].copy(), dataframe.loc[:, targets[0]].copy()

    @classmethod
    def _partition(
        cls,
        features: pd.DataFrame,
        target: pd.Series,
        request: TrainingTaskRequest,
        groups: pd.Series | None,
    ) -> TrainingRows:
        """Split labeled rows first. Unlabeled members of a holdout group stay out of evaluation training."""
        unlabeled_mask = target.map(_is_unlabeled_value)
        labeled_positions = np.flatnonzero((~unlabeled_mask).to_numpy(dtype=bool))
        unlabeled_positions = np.flatnonzero(unlabeled_mask.to_numpy(dtype=bool))
        if len(labeled_positions) < 2:
            raise ValidationError("Semi-supervised classification requires at least two labeled rows.")
        if target.iloc[labeled_positions].astype(str).nunique(dropna=False) < 2:
            raise ValidationError("Semi-supervised classification requires at least two labeled classes.")

        labeled_groups = groups.iloc[labeled_positions] if groups is not None else None
        prepared = prepare_supervised_split(
            features.iloc[labeled_positions],
            target.iloc[labeled_positions],
            request,
            groups=labeled_groups,
        )
        train_labeled_positions = labeled_positions[prepared.train_positions]
        holdout_positions = labeled_positions[prepared.holdout_positions]

        canonical_groups = canonicalize_group_series(groups) if groups is not None else None
        if canonical_groups is not None and prepared.holdout_groups is not None:
            reserved = canonical_groups.iloc[unlabeled_positions].isin(prepared.holdout_groups)
            unlabeled_positions = unlabeled_positions[~reserved.to_numpy(dtype=bool)]
        train_positions = np.sort(np.concatenate([train_labeled_positions, unlabeled_positions]))
        split = PreparedSupervisedSplit(
            train_features=features.iloc[train_positions].reset_index(drop=True),
            holdout_features=prepared.holdout_features,
            train_target=target.iloc[train_positions].reset_index(drop=True),
            holdout_target=prepared.holdout_target,
            train_groups=(
                canonical_groups.iloc[train_positions].reset_index(drop=True) if canonical_groups is not None else None
            ),
            holdout_groups=prepared.holdout_groups,
            train_positions=train_positions,
            holdout_positions=holdout_positions,
            split_facts=_membership_facts(prepared.split_facts, canonical_groups, train_positions, holdout_positions),
        )
        baseline = split.train_target.loc[~split.train_target.map(_is_unlabeled_value)].reset_index(drop=True)
        return TrainingRows(
            features, target, split, baseline_target=baseline,
            summary={
                "labeled_training_rows": len(baseline),
                "unlabeled_training_rows": len(unlabeled_positions),
                "labeled_holdout_rows": len(holdout_positions),
                "partial_target_column": target.name,
            },
        )


def _membership_facts(
    labeled_split: SplitFacts,
    canonical_groups: pd.Series | None,
    train_positions: np.ndarray,
    holdout_positions: np.ndarray,
) -> SplitFacts:
    snapshot_digest = labeled_split.source_dataset_snapshot_digest
    split_update: dict[str, Any] = {
        "eligible_row_count": len(train_positions) + len(holdout_positions),
        "train_row_count": len(train_positions),
        "train_membership_digest": membership_digest(snapshot_digest, "train", train_positions),
        "holdout_membership_digest": membership_digest(snapshot_digest, "holdout", holdout_positions),
        "evaluation_scope": "labeled_holdout_with_unlabeled_training",
    }
    if canonical_groups is not None:
        eligible_positions = np.concatenate([train_positions, holdout_positions])
        split_update.update(
            {
                "eligible_group_count": int(canonical_groups.iloc[eligible_positions].nunique()),
                "train_group_count": int(canonical_groups.iloc[train_positions].nunique()),
                "holdout_group_count": int(canonical_groups.iloc[holdout_positions].nunique()),
            }
        )
    return labeled_split.model_copy(update=split_update)


def _is_unlabeled_value(value: Any) -> bool:
    if value is None:
        return True
    try:
        if pd.isna(value):
            return True
    except TypeError:
        pass
    return isinstance(value, str) and not value.strip()
