"""Aggregate transformed model weights back to source columns and export the ranked report."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sklearn.pipeline import Pipeline

from .....exceptions import report_exception


@dataclass
class _Contribution:
    importance: float = 0.0
    effect: float = 0.0
    count: int = 0


def write_key_driver_report(
    estimator: Pipeline,
    categorical_columns: list[str],
    task_dir: Path,
) -> tuple[Path | None, dict[str, Any]]:
    driver_frame = _build_key_driver_frame(estimator, categorical_columns)
    if driver_frame is None or driver_frame.empty:
        return None, {}

    output_dir = task_dir / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    export_artifact_path = output_dir / "key_drivers.csv"
    driver_frame.to_csv(export_artifact_path, index=False)
    top_key_drivers = [
        {
            "feature": str(row.feature),
            "importance": float(row.importance),
        }
        for row in driver_frame.head(3).itertuples(index=False)
    ]
    return export_artifact_path, {
        "key_driver_report": True,
        "driver_count": int(len(driver_frame.index)),
        "top_key_drivers": top_key_drivers,
    }


def _build_key_driver_frame(estimator: Pipeline, categorical_columns: list[str]) -> pd.DataFrame | None:
    try:
        preprocess = estimator.named_steps["preprocess"]
        model = estimator.named_steps["model"]
        feature_names = list(preprocess.get_feature_names_out())
        importance_values, signed_values = _extract_driver_values(model)
    except Exception as exc:
        report_exception(exc)
        return None

    if len(feature_names) != len(importance_values):
        return None

    categories = sorted(categorical_columns, key=len, reverse=True)
    grouped: dict[str, _Contribution] = {}
    for name, importance, effect in zip(feature_names, importance_values, signed_values, strict=True):
        feature = _source_feature_name(name, categories)
        bucket = grouped.setdefault(feature, _Contribution())
        bucket.importance += float(abs(importance))
        bucket.effect += float(effect)
        bucket.count += 1

    total = sum(item.importance for item in grouped.values())
    if total <= 0:
        return None

    ranked = sorted(grouped.items(), key=lambda item: (-item[1].importance / total, item[0]))
    rows = [
        {
            "rank": rank,
            "feature": feature,
            "importance": values.importance / total,
            "raw_importance": values.importance,
            "effect_direction": _effect_direction(values.effect),
            "transformed_feature_count": values.count,
        }
        for rank, (feature, values) in enumerate(ranked, start=1)
    ]
    return pd.DataFrame(
        rows,
        columns=[
            "rank",
            "feature",
            "importance",
            "raw_importance",
            "effect_direction",
            "transformed_feature_count",
        ],
    )


def _extract_driver_values(model: Any) -> tuple[np.ndarray, np.ndarray]:
    if hasattr(model, "feature_importances_"):
        importance_values = np.asarray(model.feature_importances_, dtype=float)
        return importance_values, np.zeros_like(importance_values, dtype=float)
    if hasattr(model, "coef_"):
        coefficient_values = np.asarray(model.coef_, dtype=float)
        if coefficient_values.ndim > 1:
            signed_values = np.mean(coefficient_values, axis=0)
            importance_values = np.mean(np.abs(coefficient_values), axis=0)
        else:
            signed_values = coefficient_values
            importance_values = np.abs(coefficient_values)
        return importance_values, signed_values
    return np.asarray([], dtype=float), np.asarray([], dtype=float)


def _source_feature_name(transformed_name: str, categories_by_length: list[str]) -> str:
    # One-hot names include the category. The longest matching source column wins.
    suffix = transformed_name.split("__", 1)[-1]
    for column in categories_by_length:
        if suffix == column or suffix.startswith(f"{column}_"):
            return column
    return suffix


def _effect_direction(signed_effect: float) -> str:
    if signed_effect > 0:
        return "positive"
    if signed_effect < 0:
        return "negative"
    return "not_applicable"
