from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from .....exceptions import ValidationError
from ...contracts import (
    CandidateMetrics,
    ForecastGroupMetrics,
    ForecastIntervalFacts,
    ForecastOptions,
    ForecastSarimaBudgetFacts,
    ForecastSarimaSelectionFact,
)
from ...digests import sha256_json
from ...forecast_preparation import PreparedForecastPanel, PreparedForecastSeries, RollingForecastFold
from .contracts import (
    FORECAST_DIGEST_QUANTIZATION,
    INNER_TEMPORAL_FOLDS,
    INTERVAL_METHOD,
    SARIMA_POLICY_KEY,
    RetainedForecastAnalyzer,
    _FitBudgetTracker,
    _ForecastRun,
    _PredictionRecord,
    _SarimaSelection,
)


def _summarize_folds(
    groups: tuple[PreparedForecastSeries, ...],
    candidate_records: list[_PredictionRecord],
    baseline_records: list[_PredictionRecord],
) -> tuple[CandidateMetrics, CandidateMetrics, list[ForecastGroupMetrics], str, str]:
    candidate = _candidate_metrics(candidate_records)
    baseline = _candidate_metrics(baseline_records)
    forecast_digest = _prediction_digest(candidate_records, include_intervals=False)
    interval_digest = _prediction_digest(candidate_records, include_intervals=True)
    candidate = candidate.model_copy(
        update={
            "details": {
                "forecast_digest": forecast_digest,
                "interval_digest": interval_digest,
                "interval_method": INTERVAL_METHOD,
            }
        }
    )
    baseline = baseline.model_copy(
        update={"details": {"forecast_digest": _prediction_digest(baseline_records, include_intervals=False)}}
    )
    per_group = [
        ForecastGroupMetrics(
            group_index=group.group_index,
            metrics=_metrics_for_records(
                [record for record in candidate_records if record.group_index == group.group_index]
            ),
            baseline_metrics=_metrics_for_records(
                [record for record in baseline_records if record.group_index == group.group_index]
            ),
        )
        for group in groups
    ]
    return candidate, baseline, per_group, forecast_digest, interval_digest


def _prediction_records(
    group: PreparedForecastSeries,
    fold: RollingForecastFold,
    run: _ForecastRun,
    options: ForecastOptions,
) -> list[_PredictionRecord]:
    holdout = slice(fold.holdout_start_position, fold.holdout_end_position)
    holdout_times = group.times[holdout]
    actual = group.values[holdout]
    history = group.values[:fold.train_end_position]
    predictions = np.asarray(run.predictions, dtype=float)
    if len(predictions) != len(actual):
        raise ValidationError(
            "Forecast model returned the wrong horizon length.",
            error_code="forecast_output_length_mismatch",
            error_details={"expected": len(actual), "actual": len(predictions)},
        )
    _require_finite(predictions, "evaluation forecast", group.group_index)
    interval_radius = _residual_quantile(run.calibration_residuals, options.interval_level)
    lower = predictions - interval_radius
    upper = predictions + interval_radius
    _require_finite(lower, "evaluation lower interval", group.group_index)
    _require_finite(upper, "evaluation upper interval", group.group_index)
    mase_scale = _mase_scale(history, options.seasonal_period)
    return [
        _PredictionRecord(
            group_index=group.group_index,
            fold_index=fold.fold_index,
            forecast_time=pd.Timestamp(forecast_time),
            actual=float(actual_value),
            forecast=float(point),
            lower_bound=float(lower_bound),
            upper_bound=float(upper_bound),
            mase_scale=mase_scale,
            calibration_count=len(run.calibration_residuals),
        )
        for forecast_time, actual_value, point, lower_bound, upper_bound in zip(
            holdout_times,
            actual,
            predictions,
            lower,
            upper,
            strict=True,
        )
    ]


def _candidate_metrics(records: list[_PredictionRecord]) -> CandidateMetrics:
    metrics = _metrics_for_records(records)
    return CandidateMetrics(
        primary_metric_name="mae",
        primary_metric_value=metrics["mae"],
        metrics=metrics,
    )


def _metrics_for_records(records: list[_PredictionRecord]) -> dict[str, float]:
    if not records:
        raise ValidationError("Forecast evaluation requires prediction records.")
    actual = np.asarray([record.actual for record in records], dtype=float)
    predicted = np.asarray([record.forecast for record in records], dtype=float)
    absolute_errors = np.abs(actual - predicted)
    denominators = np.abs(actual) + np.abs(predicted)
    smape_terms = np.divide(
        2.0 * absolute_errors,
        denominators,
        out=np.zeros_like(absolute_errors),
        where=denominators > np.finfo(float).eps,
    )
    mase = np.mean(
        [abs(record.actual - record.forecast) / record.mase_scale for record in records]
    )
    metrics = {
        "mae": float(np.mean(absolute_errors)),
        "rmse": float(math.sqrt(float(np.mean(np.square(actual - predicted))))),
        "smape": float(np.mean(smape_terms)),
        "mase": float(mase),
    }
    _require_finite(np.asarray(list(metrics.values())), "forecast metrics", None)
    return metrics


def _interval_facts(
    records: list[_PredictionRecord],
    options: ForecastOptions,
) -> ForecastIntervalFacts:
    coverage = np.mean(
        [record.lower_bound <= record.actual <= record.upper_bound for record in records]
    )
    width = np.mean([record.upper_bound - record.lower_bound for record in records])
    calibration_count = sum(
        next(record.calibration_count for record in records if (record.group_index, record.fold_index) == key)
        for key in sorted({(record.group_index, record.fold_index) for record in records})
    )
    return ForecastIntervalFacts(
        method=INTERVAL_METHOD,
        interval_level=options.interval_level,
        calibration_count=calibration_count,
        empirical_coverage=float(coverage),
        mean_width=float(width),
        coverage_guaranteed=False,
    )


def _selection_facts(
    panel: PreparedForecastPanel,
    selections_by_group: dict[int, list[_SarimaSelection]],
    tracker: _FitBudgetTracker,
    *,
    retained_analyzer: RetainedForecastAnalyzer | None,
) -> list[ForecastSarimaSelectionFact]:
    if not selections_by_group:
        return []
    retained_orders = {
        group.group_index: group.sarima_order
        for group in retained_analyzer.groups
        if group.sarima_order is not None
    } if retained_analyzer is not None else {}
    attempted_by_group = tracker.attempted_by_group or {}
    facts: list[ForecastSarimaSelectionFact] = []
    for group in panel.groups:
        selections = selections_by_group.get(group.group_index, [])
        if not selections:
            continue
        selected = retained_orders.get(group.group_index) or selections[-1].selected
        attempted = attempted_by_group.get(group.group_index, 0)
        facts.append(
            ForecastSarimaSelectionFact(
                group_index=group.group_index,
                policy_key=SARIMA_POLICY_KEY,
                selected_order=selected.order,
                selected_seasonal_order=selected.seasonal_order,
                inner_fold_count=INNER_TEMPORAL_FOLDS,
                attempted_fit_count=attempted,
                converged_fit_count=attempted,
            )
        )
    return facts


def _sarima_budget_facts(tracker: _FitBudgetTracker) -> ForecastSarimaBudgetFacts:
    facts = tracker.facts()
    return ForecastSarimaBudgetFacts(
        policy_key=SARIMA_POLICY_KEY,
        attempted_fit_count=facts.attempted_fit_count,
        converged_fit_count=facts.converged_fit_count,
        warning_count=facts.warning_count,
        max_fits_per_group=tracker.budget.max_fits_per_group,
        max_total_fits=tracker.budget.max_total_fits,
        max_wall_seconds=tracker.budget.max_wall_seconds,
        budget_exhausted=False,
    )


def _prediction_digest(records: list[_PredictionRecord], *, include_intervals: bool) -> str:
    payload: list[list[Any]] = []
    for record in sorted(
        records,
        key=lambda item: (item.group_index, item.fold_index, item.forecast_time),
    ):
        row: list[Any] = [
            record.group_index,
            record.fold_index,
            record.forecast_time.isoformat(),
            round(record.forecast, FORECAST_DIGEST_QUANTIZATION),
        ]
        if include_intervals:
            row.extend(
                [
                    round(record.lower_bound, FORECAST_DIGEST_QUANTIZATION),
                    round(record.upper_bound, FORECAST_DIGEST_QUANTIZATION),
                ]
            )
        payload.append(row)
    return sha256_json(payload)


def _mase_scale(history: np.ndarray, seasonal_period: int) -> float:
    seasonal_errors = np.abs(history[seasonal_period:] - history[:-seasonal_period])
    scale = float(np.mean(seasonal_errors)) if len(seasonal_errors) else 0.0
    return max(scale, np.finfo(float).eps)


def _residual_quantile(residuals: np.ndarray, interval_level: float) -> float:
    values = np.asarray(residuals, dtype=float)
    if values.size == 0:
        raise ValidationError(
            "Residual interval calibration requires training-side residuals.",
            error_code="forecast_empty_interval_calibration",
        )
    _require_finite(values, "interval calibration residuals", None)
    radius = float(np.quantile(values, interval_level, method="higher"))
    if not math.isfinite(radius) or radius < 0:
        raise ValidationError(
            "Residual interval calibration produced an invalid radius.",
            error_code="forecast_non_finite_interval",
        )
    return radius


def _require_finite(values: np.ndarray, label: str, group_index: int | None) -> None:
    array = np.asarray(values, dtype=float)
    if array.size == 0 or not bool(np.all(np.isfinite(array))):
        details: dict[str, Any] = {"value_count": int(array.size)}
        if group_index is not None:
            details["group_index"] = group_index
        raise ValidationError(
            f"Forecast {label} must contain only finite values.",
            error_code="forecast_non_finite_output",
            error_details=details,
        )
