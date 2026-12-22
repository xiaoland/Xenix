from __future__ import annotations

import time
import warnings
from dataclasses import dataclass, replace
from typing import Any, TypedDict, Unpack

import numpy as np
import pandas as pd
from statsmodels.tsa.holtwinters import ExponentialSmoothing
from statsmodels.tsa.statespace.sarimax import SARIMAX

from .....exceptions import ValidationError
from ...contracts import (
    ForecastEvaluationFacts,
    ForecastOptions,
)
from ...forecast_preparation import (
    PreparedForecastPanel,
    PreparedForecastSeries,
    RollingForecastFold,
    build_forecast_split_facts,
    build_rolling_folds,
    rolling_positions,
)
from .contracts import (
    INNER_TEMPORAL_FOLDS,
    INTERVAL_METHOD,
    Clock,
    ForecastEngineEvaluation,
    ForecastModelKey,
    RetainedForecastAnalyzer,
    RetainedForecastGroup,
    SarimaFitBudget,
    SarimaFitOutcome,
    SarimaFitter,
    SarimaOrderSpec,
    SeasonalNaiveState,
    _FitBudgetTracker,
    _ForecastRun,
    _PredictionRecord,
    _SarimaSelection,
)


from .evidence import (
    _interval_facts,
    _prediction_records,
    _require_finite,
    _residual_quantile,
    _sarima_budget_facts,
    _selection_facts,
    _summarize_folds,
)


class _SarimaRuntimeOverrides(TypedDict, total=False):
    sarima_budget: SarimaFitBudget | None
    sarima_fitter: SarimaFitter | None
    clock: Clock

@dataclass(frozen=True)
class _SarimaRuntime:
    sarima_budget: SarimaFitBudget | None = None
    sarima_fitter: SarimaFitter | None = None
    clock: Clock = time.monotonic


def evaluate_forecast(
    panel: PreparedForecastPanel,
    *,
    model_key: ForecastModelKey | str,
    options: ForecastOptions,
    retained_analyzer: RetainedForecastAnalyzer | None = None,
    damped_trend: bool = False,
    **sarima_runtime: Unpack[_SarimaRuntimeOverrides],
) -> ForecastEngineEvaluation:
    resolved_key = ForecastModelKey(model_key)
    _validate_options_for_panel(panel, options)
    folds = build_rolling_folds(
        panel,
        options,
        minimum_training_observations=_minimum_outer_training(resolved_key, options),
    )
    split_facts = build_forecast_split_facts(panel, options, folds)
    runtime = _SarimaRuntime(**sarima_runtime)
    tracker = _new_tracker(runtime.sarima_budget, runtime.clock)
    fitter = runtime.sarima_fitter or _fit_statsmodels_sarima
    candidate_records, baseline_records, selections_by_group = _evaluate_folds(
        panel.groups, folds, options, _ForecastModels(resolved_key, tracker, fitter, damped_trend)
    )
    candidate, baseline, per_group, forecast_digest, interval_digest = _summarize_folds(
        panel.groups, candidate_records, baseline_records
    )
    interval_facts = _interval_facts(candidate_records, options)
    selection_facts = _selection_facts(
        panel,
        selections_by_group,
        tracker,
        retained_analyzer=retained_analyzer,
    )
    facts = ForecastEvaluationFacts(
        split=split_facts,
        preparation=panel.preparation_facts,
        per_group=per_group,
        intervals=interval_facts,
        forecast_digest=forecast_digest,
        interval_digest=interval_digest,
        sarima_selection=selection_facts,
        sarima_budget=(
            _sarima_budget_facts(tracker)
            if resolved_key is ForecastModelKey.SARIMA
            else None
        ),
    )
    return ForecastEngineEvaluation(
        candidate=candidate,
        baseline=baseline,
        facts=facts,
        records=tuple(candidate_records),
        budget_facts=tracker.facts(),
    )


@dataclass(frozen=True)
class _ForecastModels:
    resolved_key: ForecastModelKey
    tracker: _FitBudgetTracker
    fitter: SarimaFitter
    damped_trend: bool


def _evaluate_folds(
    groups: tuple[PreparedForecastSeries, ...],
    folds: tuple[RollingForecastFold, ...],
    options: ForecastOptions,
    models: _ForecastModels,
) -> tuple[list[_PredictionRecord], list[_PredictionRecord], dict[int, list[_SarimaSelection]]]:
    candidate_records: list[_PredictionRecord] = []
    baseline_records: list[_PredictionRecord] = []
    selections_by_group: dict[int, list[_SarimaSelection]] = {}

    baseline_models = replace(models, resolved_key=ForecastModelKey.SEASONAL_NAIVE, damped_trend=False)
    for group in groups:
        for fold in folds:
            history = group.values[: fold.train_end_position]
            candidate_run = _forecast_from_history(history, options, group.group_index, models)
            baseline_run = (
                candidate_run
                if models.resolved_key is ForecastModelKey.SEASONAL_NAIVE
                else _forecast_from_history(history, options, group.group_index, baseline_models)
            )
            if candidate_run.sarima_selection is not None:
                selections_by_group.setdefault(group.group_index, []).append(candidate_run.sarima_selection)
            candidate_records.extend(
                _prediction_records(group, fold, candidate_run, options)
            )
            baseline_records.extend(
                _prediction_records(group, fold, baseline_run, options)
            )

    return candidate_records, baseline_records, selections_by_group


def fit_full_history(
    panel: PreparedForecastPanel,
    *,
    model_key: ForecastModelKey | str,
    options: ForecastOptions,
    damped_trend: bool = False,
    **sarima_runtime: Unpack[_SarimaRuntimeOverrides],
) -> RetainedForecastAnalyzer:
    resolved_key = ForecastModelKey(model_key)
    _validate_options_for_panel(panel, options)
    build_rolling_folds(
        panel,
        options,
        minimum_training_observations=_minimum_outer_training(resolved_key, options),
    )
    runtime = _SarimaRuntime(**sarima_runtime)
    models = _ForecastModels(
        resolved_key, _new_tracker(runtime.sarima_budget, runtime.clock),
        runtime.sarima_fitter or _fit_statsmodels_sarima, damped_trend,
    )
    retained_groups: list[RetainedForecastGroup] = []
    for group in panel.groups:
        run = _forecast_from_history(group.values, options, group.group_index, models)
        radius = _residual_quantile(run.calibration_residuals, options.interval_level)
        retained_groups.append(
            RetainedForecastGroup(
                group_index=group.group_index,
                group_value=group.group_value,
                state=run.state,
                interval_radius=radius,
                calibration_count=len(run.calibration_residuals),
                sarima_order=(
                    run.sarima_selection.selected if run.sarima_selection is not None else None
                ),
            )
        )
    return RetainedForecastAnalyzer(
        model_key=resolved_key,
        time_column=panel.columns.time,
        target_column=panel.columns.target,
        group_column=panel.columns.group,
        frequency=panel.frequency,
        calendar_anchor=panel.calendar_anchor,
        last_time=panel.last_time,
        seasonal_period=options.seasonal_period,
        interval_level=options.interval_level,
        interval_method=INTERVAL_METHOD,
        groups=tuple(retained_groups),
    )


def apply_future_forecast(
    analyzer: RetainedForecastAnalyzer,
    *,
    horizon: int,
) -> pd.DataFrame:
    if horizon < 1 or horizon > 365:
        raise ValidationError(
            "Forecast apply horizon must be between 1 and 365 periods.",
            error_code="forecast_invalid_horizon",
        )
    future_times = _future_times(analyzer, horizon)
    rows: list[dict[str, Any]] = []
    for group in analyzer.groups:
        predictions = _forecast_retained_state(analyzer.model_key, group.state, horizon)
        _require_finite(predictions, "future forecast", group.group_index)
        lower = predictions - group.interval_radius
        upper = predictions + group.interval_radius
        _require_finite(lower, "future lower interval", group.group_index)
        _require_finite(upper, "future upper interval", group.group_index)
        for forecast_time, point, lower_bound, upper_bound in zip(
            future_times, predictions, lower, upper, strict=True
        ):
            row: dict[str, Any] = {
                "forecast_time": forecast_time.isoformat(),
                "forecast": float(point),
                "lower_bound": float(lower_bound),
                "upper_bound": float(upper_bound),
                "model_key": analyzer.model_key.value,
                "interval_method": analyzer.interval_method,
                "interval_level": analyzer.interval_level,
                "horizon": horizon,
            }
            if analyzer.group_column is not None:
                row[analyzer.group_column] = group.group_value
            rows.append(row)
    columns = [analyzer.group_column] if analyzer.group_column is not None else []
    columns.extend(
        [
            "forecast_time",
            "forecast",
            "lower_bound",
            "upper_bound",
            "model_key",
            "interval_method",
            "interval_level",
            "horizon",
        ]
    )
    result = pd.DataFrame(rows).loc[:, columns]
    key_columns = ["forecast_time"] if analyzer.group_column is None else [analyzer.group_column, "forecast_time"]
    if result.duplicated(subset=key_columns).any():
        raise ValidationError(
            "Forecast apply produced duplicate future keys.",
            error_code="forecast_duplicate_output_key",
        )
    return result.reset_index(drop=True)


def _forecast_from_history(
    history: np.ndarray,
    options: ForecastOptions,
    group_index: int,
    models: _ForecastModels,
) -> _ForecastRun:
    model_key = models.resolved_key
    if model_key is ForecastModelKey.SARIMA:
        return _fit_selected_sarima(
            history,
            options=options,
            group_index=group_index,
            tracker=models.tracker,
            sarima_fitter=models.fitter,
        )

    minimum = _base_history_requirement(model_key, options)
    inner_folds = rolling_positions(
        observation_count=len(history),
        horizon=options.horizon,
        window_count=INNER_TEMPORAL_FOLDS,
        minimum_training_observations=minimum,
    )
    residuals: list[float] = []
    for train_end, holdout_start, holdout_end in inner_folds:
        _inner_state, predictions = _fit_direct_model(
            history[:train_end],
            model_key=model_key,
            options=options,
            damped_trend=models.damped_trend,
        )
        actual = history[holdout_start:holdout_end]
        residuals.extend(np.abs(actual - predictions).astype(float).tolist())
    state, predictions = _fit_direct_model(
        history,
        model_key=model_key,
        options=options,
        damped_trend=models.damped_trend,
    )
    return _ForecastRun(
        predictions=predictions,
        calibration_residuals=np.asarray(residuals, dtype=float),
        state=state,
    )


def _fit_direct_model(
    history: np.ndarray,
    *,
    model_key: ForecastModelKey,
    options: ForecastOptions,
    damped_trend: bool,
) -> tuple[Any, np.ndarray]:
    if model_key is ForecastModelKey.SEASONAL_NAIVE:
        state = SeasonalNaiveState(
            history=np.asarray(history, dtype=float).copy(),
            seasonal_period=options.seasonal_period,
        )
        predictions = _seasonal_naive_forecast(
            state.history,
            state.seasonal_period,
            options.horizon,
        )
        return state, predictions
    if model_key is ForecastModelKey.HOLT_WINTERS:
        try:
            with warnings.catch_warnings(record=True):
                warnings.simplefilter("always")
                fitted = ExponentialSmoothing(
                    np.asarray(history, dtype=float),
                    trend="add",
                    damped_trend=damped_trend,
                    seasonal="add",
                    seasonal_periods=options.seasonal_period,
                    initialization_method="estimated",
                ).fit(optimized=True)
        except Exception as exc:
            raise ValidationError(
                "Holt-Winters initialization or fit failed.",
                error_code="forecast_holt_winters_fit_failed",
                error_details={"exception_type": type(exc).__name__},
            ) from exc
        optimizer_result = getattr(fitted, "mle_retvals", None)
        optimizer_success = getattr(optimizer_result, "success", True)
        if optimizer_success is False:
            raise ValidationError(
                "Holt-Winters optimization did not converge.",
                error_code="forecast_holt_winters_nonconvergence",
            )
        predictions = np.asarray(fitted.forecast(options.horizon), dtype=float)
        _require_finite(predictions, "Holt-Winters forecast", None)
        return fitted, predictions
    raise ValidationError(
        f"Forecast model '{model_key.value}' is not a direct model.",
        error_code="forecast_unknown_model",
    )


def _fit_selected_sarima(
    history: np.ndarray,
    *,
    options: ForecastOptions,
    group_index: int,
    tracker: _FitBudgetTracker,
    sarima_fitter: SarimaFitter,
) -> _ForecastRun:
    inner_folds = rolling_positions(
        observation_count=len(history),
        horizon=options.horizon,
        window_count=INNER_TEMPORAL_FOLDS,
        minimum_training_observations=_base_history_requirement(ForecastModelKey.SARIMA, options),
    )
    attempted_before = tracker.attempted_fit_count
    converged_before = tracker.converged_fit_count
    candidate_scores: list[tuple[float, int, SarimaOrderSpec, np.ndarray]] = []
    for policy_index, order in enumerate(_sarima_order_policy(options.seasonal_period)):
        residuals: list[float] = []
        for train_end, holdout_start, holdout_end in inner_folds:
            outcome = tracker.fit(
                group_index=group_index,
                values=history[:train_end],
                order=order,
                fitter=sarima_fitter,
            )
            predictions = _forecast_sarima_outcome(outcome, options.horizon, group_index)
            actual = history[holdout_start:holdout_end]
            residuals.extend(np.abs(actual - predictions).astype(float).tolist())
        residual_array = np.asarray(residuals, dtype=float)
        candidate_scores.append((float(np.mean(residual_array)), policy_index, order, residual_array))
    _score, _policy_index, selected_order, selected_residuals = min(
        candidate_scores,
        key=lambda item: (item[0], item[1]),
    )
    final_outcome = tracker.fit(
        group_index=group_index,
        values=history,
        order=selected_order,
        fitter=sarima_fitter,
    )
    predictions = _forecast_sarima_outcome(final_outcome, options.horizon, group_index)
    selection = _SarimaSelection(
        group_index=group_index,
        selected=selected_order,
        inner_residuals=selected_residuals,
        attempted_fit_count=tracker.attempted_fit_count - attempted_before,
        converged_fit_count=tracker.converged_fit_count - converged_before,
    )
    return _ForecastRun(
        predictions=predictions,
        calibration_residuals=selected_residuals,
        state=final_outcome.fitted_model,
        sarima_selection=selection,
    )


def _fit_statsmodels_sarima(values: np.ndarray, order: SarimaOrderSpec) -> SarimaFitOutcome:
    # Non-default SARIMAX construction: trend="n" (the differencing orders carry
    # the level), and stationarity/invertibility enforcement is left off so the
    # bounded order search is not pre-rejected at initialization. Convergence is
    # judged from mle_retvals["converged"] below, not the parameter transform.
    caught: list[warnings.WarningMessage]
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        fitted = SARIMAX(
            np.asarray(values, dtype=float),
            order=order.order,
            seasonal_order=order.seasonal_order,
            trend="n",
            enforce_stationarity=False,
            enforce_invertibility=False,
        ).fit(disp=False, maxiter=100)
    mle_retvals = getattr(fitted, "mle_retvals", {})
    converged = bool(mle_retvals.get("converged", False)) if isinstance(mle_retvals, dict) else False
    warning_codes = tuple(sorted({type(item.message).__name__ for item in caught}))
    return SarimaFitOutcome(
        fitted_model=fitted,
        converged=converged,
        warning_codes=warning_codes,
    )


def _forecast_sarima_outcome(
    outcome: SarimaFitOutcome,
    horizon: int,
    group_index: int,
) -> np.ndarray:
    try:
        predictions = np.asarray(outcome.fitted_model.forecast(steps=horizon), dtype=float)
    except Exception as exc:
        raise ValidationError(
            "SARIMA forecast generation failed; the task was rejected without fallback.",
            error_code="forecast_sarima_output_failed",
            error_details={"group_index": group_index, "exception_type": type(exc).__name__},
        ) from exc
    _require_finite(predictions, "SARIMA forecast", group_index)
    return predictions


def _seasonal_naive_forecast(history: np.ndarray, seasonal_period: int, horizon: int) -> np.ndarray:
    if len(history) < seasonal_period:
        raise ValidationError(
            "Seasonal-naive forecasting requires one complete seasonal cycle.",
            error_code="forecast_insufficient_seasonal_history",
        )
    seasonal_pattern = np.asarray(history[-seasonal_period:], dtype=float)
    return np.resize(seasonal_pattern, horizon).astype(float, copy=False)


def _forecast_retained_state(
    model_key: ForecastModelKey,
    state: Any,
    horizon: int,
) -> np.ndarray:
    if model_key is ForecastModelKey.SEASONAL_NAIVE:
        if not isinstance(state, SeasonalNaiveState):
            raise ValidationError(
                "The retained seasonal-naive analyzer state is invalid.",
                error_code="forecast_invalid_analyzer",
            )
        return _seasonal_naive_forecast(state.history, state.seasonal_period, horizon)
    try:
        predictions = np.asarray(state.forecast(horizon), dtype=float)
    except TypeError:
        predictions = np.asarray(state.forecast(steps=horizon), dtype=float)
    return predictions


def _future_times(analyzer: RetainedForecastAnalyzer, horizon: int) -> pd.DatetimeIndex:
    if analyzer.frequency == "daily":
        return pd.date_range(analyzer.last_time + pd.Timedelta(days=1), periods=horizon, freq="D")
    if analyzer.frequency == "weekly":
        return pd.date_range(analyzer.last_time + pd.Timedelta(days=7), periods=horizon, freq="7D")
    if analyzer.calendar_anchor == "month_start":
        return pd.date_range(analyzer.last_time + pd.offsets.MonthBegin(1), periods=horizon, freq="MS")
    if analyzer.calendar_anchor == "month_end":
        return pd.date_range(analyzer.last_time + pd.offsets.MonthEnd(1), periods=horizon, freq="ME")
    day = int(analyzer.calendar_anchor.removeprefix("day:"))
    return pd.DatetimeIndex(
        [analyzer.last_time + pd.DateOffset(months=offset, day=day) for offset in range(1, horizon + 1)]
    )


def _minimum_outer_training(model_key: ForecastModelKey, options: ForecastOptions) -> int:
    return _base_history_requirement(model_key, options) + (INNER_TEMPORAL_FOLDS * options.horizon)


def _base_history_requirement(model_key: ForecastModelKey, options: ForecastOptions) -> int:
    cycles = {
        ForecastModelKey.SEASONAL_NAIVE: 1,
        ForecastModelKey.HOLT_WINTERS: 2,
        ForecastModelKey.SARIMA: 4,
    }[model_key]
    return cycles * options.seasonal_period


def _sarima_order_policy(seasonal_period: int) -> tuple[SarimaOrderSpec, ...]:
    return (
        SarimaOrderSpec((0, 1, 0), (0, 1, 0, seasonal_period)),
        SarimaOrderSpec((1, 1, 0), (0, 1, 0, seasonal_period)),
        SarimaOrderSpec((0, 1, 1), (0, 1, 0, seasonal_period)),
        SarimaOrderSpec((1, 1, 0), (1, 1, 0, seasonal_period)),
    )


def _validate_options_for_panel(panel: PreparedForecastPanel, options: ForecastOptions) -> None:
    if options.frequency != "auto" and options.frequency != panel.frequency:
        raise ValidationError(
            "Prepared forecast cadence differs from the requested frequency.",
            error_code="forecast_frequency_mismatch",
        )


def _new_tracker(budget: SarimaFitBudget | None, clock: Clock) -> _FitBudgetTracker:
    resolved_budget = budget or SarimaFitBudget()
    return _FitBudgetTracker(
        budget=resolved_budget,
        clock=clock,
        started_at=clock(),
    )
