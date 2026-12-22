from __future__ import annotations

from abc import abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypedDict

import joblib
import pandas as pd
from pydantic import BaseModel, Field
from sklearn.base import clone
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.model_selection import GridSearchCV
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from .....exceptions import ValidationError
from ...contracts import (
    ApplySummary,
    ApplyTaskRequest,
    ApplyTaskResult,
    EvaluateTaskRequest,
    EvaluateTaskResult,
    FitTaskRequest,
    FitTaskResult,
    HyperparameterTuningTaskRequest,
    HyperparameterTuningTaskResult,
    PreparationFacts,
    SplitFacts,
    TaskRequestBase,
    TrainingTaskRequest,
    TuningSummary,
)
from ...dataset_loader import load_dataset, load_holdout_frame
from ...evaluation import (
    build_dummy_baseline_metrics,
    build_evaluation_comparison,
    build_metric_snapshot,
    scoring_name_for_policy,
)
from ...preparation import (
    PreparedSupervisedSplit,
    attach_evaluation_context,
    build_group_aware_cv,
    build_tabular_preparation_facts,
    prepare_supervised_split,
    read_evaluation_context,
)
from ...types import ModelServiceBase
from .key_drivers import write_key_driver_report


@dataclass(frozen=True)
class TrainingRows:
    """Full application data, evaluation split and the labeled rows used by the baseline."""

    features: pd.DataFrame
    target: pd.Series
    split: PreparedSupervisedSplit
    baseline_target: pd.Series
    summary: dict[str, Any] = field(default_factory=dict)


class _TrainingArtifacts(TypedDict):
    model_artifact_path: str
    final_model_artifact_path: str
    holdout_artifact_path: str
    export_artifact_path: str | None
    split_facts: SplitFacts
    preparation_facts: PreparationFacts
    result_summary: dict[str, Any]


class NumericAndCategoricalModelService(ModelServiceBase):
    scaler_for_numeric: bool = False
    dense_preprocessing: bool = False

    @classmethod
    def fit(cls, request: FitTaskRequest, task_dir: Path) -> FitTaskResult:
        rows = cls._training_rows(request)
        params = cls.validate_params(request.manual_training.params)
        kwargs = cls._estimator_kwargs(params)
        estimator = cls._build_pipeline(**kwargs)
        estimator.fit(rows.split.train_features, rows.split.train_target)
        artifacts = cls._save_training(task_dir, rows, estimator, cls._build_pipeline(**kwargs))
        return FitTaskResult(
            task_id=request.task_id,
            evaluation_kind=request.evaluation_kind,
            evaluation_policy=request.evaluation_policy,
            model_key=cls.key,
            params=params.model_dump(mode="json"),
            **artifacts,
        )

    @classmethod
    def tune(cls, request: HyperparameterTuningTaskRequest, task_dir: Path) -> HyperparameterTuningTaskResult:
        rows = cls._training_rows(request)
        split = rows.split
        grid = cls.validate_param_grid(request.hyperparameter_tuning.param_grid)
        cv, fit_groups = build_group_aware_cv(
            request.evaluation_policy, request.evaluation_kind, split.train_target, split.train_groups,
        )
        search = GridSearchCV(
            estimator=cls._build_pipeline(),
            param_grid=cls._build_param_grid(grid),
            cv=cv,
            scoring=scoring_name_for_policy(request.evaluation_policy),
            n_jobs=1,
        )
        search.fit(split.train_features, split.train_target, groups=fit_groups)
        estimator = search.best_estimator_
        artifacts = cls._save_training(task_dir, rows, estimator, clone(estimator))
        best_params = {str(key): value for key, value in search.best_params_.items()}
        return HyperparameterTuningTaskResult(
            task_id=request.task_id,
            evaluation_kind=request.evaluation_kind,
            evaluation_policy=request.evaluation_policy,
            model_key=cls.key,
            best_params=best_params,
            tuning_summary=TuningSummary(
                best_params=best_params,
                cv_summary={
                    "best_score": float(search.best_score_),
                    "candidate_count": len(search.cv_results_["params"]),
                },
            ),
            **artifacts,
        )

    @classmethod
    def _save_training(
        cls,
        task_dir: Path,
        rows: TrainingRows,
        evaluation_model: Pipeline,
        final_model: Pipeline,
    ) -> _TrainingArtifacts:
        """Keep the evaluation model intact. Refit a distinct model for application on all eligible rows."""
        split = rows.split
        facts = build_tabular_preparation_facts(evaluation_model, split.train_features)
        final_model.fit(rows.features, rows.target)

        stem = cls.key.replace(".", "_")
        model_path = task_dir / "models" / f"{stem}.joblib"
        final_path = task_dir / "models" / f"{stem}-final.joblib"
        holdout_path = task_dir / "input" / "holdout.pkl"
        model_path.parent.mkdir(parents=True, exist_ok=True)
        holdout_path.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump(evaluation_model, model_path)
        joblib.dump(final_model, final_path)

        holdout = split.holdout_features.copy()
        holdout[rows.target.name] = split.holdout_target
        attach_evaluation_context(
            holdout,
            training_target=rows.baseline_target,
            split_facts=split.split_facts,
            preparation_facts=facts,
        )
        holdout.to_pickle(holdout_path)
        report_path, summary = write_key_driver_report(
            final_model, cls._categorical_selector(rows.features), task_dir,
        )
        return _TrainingArtifacts(
            model_artifact_path=str(model_path),
            final_model_artifact_path=str(final_path),
            holdout_artifact_path=str(holdout_path),
            export_artifact_path=str(report_path) if report_path is not None else None,
            split_facts=split.split_facts,
            preparation_facts=facts,
            result_summary={
                **summary,
                **rows.summary,
                "evaluation_model_training_scope": "holdout_train_split",
                "apply_model_training_scope": "all_eligible_rows",
            },
        )

    @classmethod
    def evaluate(cls, request: EvaluateTaskRequest, task_dir: Path) -> EvaluateTaskResult:
        estimator = joblib.load(request.evaluate_model.trained_model_artifact_path)
        holdout = load_holdout_frame(Path(request.evaluate_model.holdout_artifact_path))
        baseline_training_target, split_facts, preparation_facts = read_evaluation_context(holdout)
        X_eval, y_eval = cls._select_xy(holdout, request)
        y_pred = estimator.predict(X_eval)
        y_proba = estimator.predict_proba(X_eval) if hasattr(estimator, "predict_proba") else None
        classes = getattr(estimator, "classes_", None)
        metrics = build_metric_snapshot(
            request.evaluation_kind,
            y_eval,
            y_pred,
            y_proba=y_proba,
            classes=classes,
        )
        baseline_metrics = build_dummy_baseline_metrics(
            request.evaluation_kind,
            baseline_training_target,
            y_eval,
        )

        return EvaluateTaskResult(
            task_id=request.task_id,
            evaluation_kind=request.evaluation_kind,
            evaluation_policy=request.evaluation_policy,
            trained_model_id=request.evaluate_model.trained_model_id,
            model_key=cls.key,
            evaluation=metrics,
            baseline_evaluation=baseline_metrics,
            comparison=build_evaluation_comparison(request.evaluation_policy, metrics, baseline_metrics),
            split_facts=split_facts,
            preparation_facts=preparation_facts,
        )

    @classmethod
    def apply(cls, request: ApplyTaskRequest, task_dir: Path) -> ApplyTaskResult:
        estimator = joblib.load(request.apply_model.trained_model_artifact_path)
        result_frames: list[pd.DataFrame] = []
        for input_file in request.input_files:
            dataframe = load_dataset(Path(input_file.absolute_path))
            missing = [column for column in request.feature_columns if column not in dataframe.columns]
            if missing:
                raise ValidationError(
                    f"Apply input '{input_file.file_name}' is missing required columns: {', '.join(missing)}."
                )
            X_apply = dataframe.loc[:, request.feature_columns].copy()
            predictions = estimator.predict(X_apply)
            result_frame = dataframe.copy()
            result_frame["prediction"] = predictions
            if len(request.input_files) > 1:
                result_frame["source_file"] = input_file.file_name
            result_frames.append(result_frame)

        output_dir = task_dir / "output"
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / "predictions.csv"
        pd.concat(result_frames, ignore_index=True).to_csv(output_path, index=False)
        return ApplyTaskResult(
            task_id=request.task_id,
            trained_model_id=request.apply_model.trained_model_id,
            model_key=cls.key,
            output_file_path=str(output_path),
            summary=ApplySummary(
                row_count=int(sum(len(frame.index) for frame in result_frames)),
                input_file_count=len(request.input_files),
                prediction_column_name="prediction",
            ),
            source_dataset_ids=[item.dataset_id for item in request.input_files if item.dataset_id],
            source_artifact_ids=[item.artifact_id for item in request.input_files if item.artifact_id],
        )

    @classmethod
    def _training_rows(cls, request: TrainingTaskRequest) -> TrainingRows:
        dataframe = load_dataset(Path(request.dataset_source_path))
        features, target = cls._select_xy(dataframe, request)
        group_columns = request.group_columns
        if len(group_columns) > 1:
            raise ValidationError("Supervised evaluation accepts at most one group column.")
        if set(group_columns) & set(features.columns):
            raise ValidationError("The group column cannot also be a model feature.")
        if target.name in group_columns:
            raise ValidationError("The group column cannot also be the target.")
        groups = dataframe.loc[:, group_columns[0]].copy() if group_columns else None
        return cls._partition(features, target, request, groups)

    @classmethod
    def _select_xy(cls, dataframe: pd.DataFrame, request: TaskRequestBase) -> tuple[pd.DataFrame, pd.Series]:
        selection = request.column_selection
        if len(selection.target_columns) != 1:
            raise ValidationError("The current model services require exactly one target column.")
        features = dataframe.loc[:, selection.feature_columns].copy()
        target = dataframe.loc[:, selection.target_columns[0]].copy()
        return features, target

    @classmethod
    def _partition(
        cls,
        features: pd.DataFrame,
        target: pd.Series,
        request: TrainingTaskRequest,
        groups: pd.Series | None,
    ) -> TrainingRows:
        split = prepare_supervised_split(features, target, request, groups=groups)
        return TrainingRows(features, target, split, baseline_target=split.train_target)

    @classmethod
    def _build_pipeline(cls, **estimator_kwargs: Any) -> Pipeline:
        return Pipeline(
            steps=[
                ("preprocess", cls._build_preprocessor()),
                ("model", cls._build_estimator(**estimator_kwargs)),
            ]
        )

    @classmethod
    def _build_preprocessor(cls) -> ColumnTransformer:
        numeric_transformer_steps: list[tuple[str, Any]] = [
            ("imputer", SimpleImputer(strategy="median")),
        ]
        if cls.scaler_for_numeric:
            numeric_transformer_steps.append(("scaler", StandardScaler()))
        numeric_transformer = Pipeline(steps=numeric_transformer_steps)
        encoder_kwargs: dict[str, Any] = {"handle_unknown": "ignore"}
        if cls.dense_preprocessing:
            encoder_kwargs["sparse_output"] = False
        categorical_transformer = Pipeline(
            steps=[
                ("imputer", SimpleImputer(strategy="most_frequent")),
                ("encoder", OneHotEncoder(**encoder_kwargs)),
            ]
        )
        return ColumnTransformer(
            transformers=[
                ("numeric", numeric_transformer, cls._numeric_selector),
                ("categorical", categorical_transformer, cls._categorical_selector),
            ],
            sparse_threshold=0.0 if cls.dense_preprocessing else 0.3,
        )

    @staticmethod
    def _numeric_selector(dataframe: pd.DataFrame) -> list[str]:
        return dataframe.select_dtypes(include=["number", "bool"]).columns.tolist()

    @staticmethod
    def _categorical_selector(dataframe: pd.DataFrame) -> list[str]:
        return dataframe.select_dtypes(exclude=["number", "bool"]).columns.tolist()

    @classmethod
    def _estimator_kwargs(cls, params_model: BaseModel) -> dict[str, Any]:
        return params_model.model_dump(exclude_none=True, by_alias=True)

    @classmethod
    def _build_param_grid(cls, param_grid_model: BaseModel) -> dict[str, list[Any]]:
        payload = param_grid_model.model_dump(mode="json", by_alias=True)
        return {
            f"model__{key}": [cls._normalize_grid_value(key, value) for value in values]
            for key, values in payload.items()
        }

    @classmethod
    def _normalize_grid_value(cls, key: str, value: Any) -> Any:
        if key == "max_depth" and value == 0:
            return None
        if key == "max_features" and value == "all":
            return 1.0
        return value

    @classmethod
    @abstractmethod
    def _build_estimator(cls, **estimator_kwargs: Any) -> Any:
        raise NotImplementedError


class BooleanGridModel(BaseModel):
    fit_intercept: list[bool] = Field(
        default=[True, False],
        min_length=1,
        description="Candidate values for fit_intercept.",
    )
