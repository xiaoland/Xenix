from __future__ import annotations

from inspect import Parameter, Signature
from typing import Any

import numpy as np
from pydantic import BaseModel
from sklearn.base import BaseEstimator, ClassifierMixin
from sklearn.calibration import CalibratedClassifierCV
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import AdaBoostClassifier, ExtraTreesClassifier, GradientBoostingClassifier, HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.naive_bayes import GaussianNB, MultinomialNB
from sklearn.neural_network import MLPClassifier
from sklearn.neighbors import KNeighborsClassifier
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import LabelEncoder, MinMaxScaler, OneHotEncoder
from sklearn.svm import LinearSVC, SVC
from sklearn.tree import DecisionTreeClassifier

from ...storage.models import ProblemKind
from ._tree_parameters import adaboost_parameter_grid, tree_estimator_parameters
from .base import NumericAndCategoricalModelService
# Persisted analyzers and callers still resolve these names through this module.
from .classification_semisupervised import (
    LabelPropagationClassificationService as LabelPropagationClassificationService,
    LabelPropagationClassifier as LabelPropagationClassifier,
    LabelPropagationParams as LabelPropagationParams,
    LabelSpreadingClassificationService as LabelSpreadingClassificationService,
    LabelSpreadingClassifier as LabelSpreadingClassifier,
    LabelSpreadingParams as LabelSpreadingParams,
    SelfTrainingClassificationParams as SelfTrainingClassificationParams,
    SelfTrainingClassificationService as SelfTrainingClassificationService,
    SelfTrainingLogisticClassifier as SelfTrainingLogisticClassifier,
)

from .classification_params import (
    AdaBoostClassificationParamGrid as AdaBoostClassificationParamGrid,
    AdaBoostClassificationParams as AdaBoostClassificationParams,
    CalibratedLinearSVCClassificationParamGrid as CalibratedLinearSVCClassificationParamGrid,
    CalibratedLinearSVCClassificationParams as CalibratedLinearSVCClassificationParams,
    DecisionTreeClassificationParamGrid as DecisionTreeClassificationParamGrid,
    DecisionTreeClassificationParams as DecisionTreeClassificationParams,
    ExtraTreesClassificationParamGrid as ExtraTreesClassificationParamGrid,
    ExtraTreesClassificationParams as ExtraTreesClassificationParams,
    GradientBoostingClassificationParamGrid as GradientBoostingClassificationParamGrid,
    GradientBoostingClassificationParams as GradientBoostingClassificationParams,
    HistGradientBoostingClassificationParamGrid as HistGradientBoostingClassificationParamGrid,
    HistGradientBoostingClassificationParams as HistGradientBoostingClassificationParams,
    KNeighborsClassificationParamGrid as KNeighborsClassificationParamGrid,
    KNeighborsClassificationParams as KNeighborsClassificationParams,
    LightGBMClassificationParamGrid as LightGBMClassificationParamGrid,
    LightGBMClassificationParams as LightGBMClassificationParams,
    LogisticRegressionParamGrid as LogisticRegressionParamGrid,
    LogisticRegressionParams as LogisticRegressionParams,
    MLPClassificationParamGrid as MLPClassificationParamGrid,
    MLPClassificationParams as MLPClassificationParams,
    MultinomialNBClassificationParamGrid as MultinomialNBClassificationParamGrid,
    MultinomialNBClassificationParams as MultinomialNBClassificationParams,
    NaiveBayesClassificationParamGrid as NaiveBayesClassificationParamGrid,
    NaiveBayesClassificationParams as NaiveBayesClassificationParams,
    RandomForestClassificationParamGrid as RandomForestClassificationParamGrid,
    RandomForestClassificationParams as RandomForestClassificationParams,
    SVCClassificationParamGrid as SVCClassificationParamGrid,
    SVCClassificationParams as SVCClassificationParams,
    XGBoostClassificationParamGrid as XGBoostClassificationParamGrid,
    XGBoostClassificationParams as XGBoostClassificationParams,
)

_XGB_CLASSIFIER_DEFAULTS = dict(
    n_estimators=200,
    learning_rate=0.1,
    max_depth=3,
    min_child_weight=1.0,
    subsample=1.0,
    colsample_bytree=1.0,
    reg_lambda=1.0,
    eval_metric="logloss",
    random_state=42,
    n_jobs=1,
)
_XGB_CLASSIFIER_PARAMETERS = Signature(
    Parameter(name, Parameter.POSITIONAL_OR_KEYWORD, default=default)
    for name, default in _XGB_CLASSIFIER_DEFAULTS.items()
)


class LabelEncodedXGBClassifier(BaseEstimator, ClassifierMixin):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        # Retain the positional and keyword constructor contract and sklearn's flat parameter surface.
        bound = _XGB_CLASSIFIER_PARAMETERS.bind(*args, **kwargs)
        bound.apply_defaults()
        for name, value in bound.arguments.items():
            setattr(self, name, value)

    def get_params(self, deep: bool = True) -> dict[str, Any]:
        params: dict[str, Any] = {}
        for name in sorted(_XGB_CLASSIFIER_DEFAULTS):
            value = getattr(self, name)
            if deep and hasattr(value, "get_params") and not isinstance(value, type):
                params.update((f"{name}__{key}", nested) for key, nested in value.get_params().items())
            params[name] = value
        return params

    def fit(self, X: Any, y: Any) -> "LabelEncodedXGBClassifier":
        from xgboost import XGBClassifier

        self.label_encoder_ = LabelEncoder()
        encoded_y = self.label_encoder_.fit_transform(y)
        self.classes_ = self.label_encoder_.classes_
        self.estimator_ = XGBClassifier(**self.get_params(deep=False))
        self.estimator_.fit(X, encoded_y)
        return self

    def predict(self, X: Any) -> np.ndarray:
        encoded = np.asarray(self.estimator_.predict(X), dtype=int)
        return self.label_encoder_.inverse_transform(encoded)

    def predict_proba(self, X: Any) -> np.ndarray:
        return self.estimator_.predict_proba(X)

    @property
    def feature_importances_(self) -> np.ndarray:
        return np.asarray(self.estimator_.feature_importances_, dtype=float)


class LogisticRegressionService(NumericAndCategoricalModelService):
    key = "classification.logistic_regression"
    display_name = "Logistic Regression"
    problem_kind = ProblemKind.CLASSIFICATION
    family = "Linear baseline"
    guidance = "Fast baseline for customer outcome classification with clear probability scores."
    recommendation_tier = 10
    params_model = LogisticRegressionParams
    param_grid_model = LogisticRegressionParamGrid
    scaler_for_numeric = True

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> LogisticRegression:
        kwargs = dict(estimator_kwargs)
        kwargs.setdefault("random_state", 42)
        kwargs.setdefault("solver", "lbfgs")
        return LogisticRegression(**kwargs)


class NaiveBayesClassificationService(NumericAndCategoricalModelService):
    key = "classification.naive_bayes"
    display_name = "Naive Bayes Classifier"
    problem_kind = ProblemKind.CLASSIFICATION
    family = "Probabilistic baseline"
    guidance = "Simple probabilistic model that is useful as a quick classification benchmark."
    recommendation_tier = 20
    params_model = NaiveBayesClassificationParams
    param_grid_model = NaiveBayesClassificationParamGrid
    scaler_for_numeric = True
    dense_preprocessing = True

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> GaussianNB:
        return GaussianNB(**estimator_kwargs)


class RandomForestClassificationService(NumericAndCategoricalModelService):
    key = "classification.random_forest"
    display_name = "Random Forest Classifier"
    problem_kind = ProblemKind.CLASSIFICATION
    family = "Tree ensemble"
    guidance = "Robust nonlinear benchmark for mixed customer and operations data."
    recommendation_tier = 35
    params_model = RandomForestClassificationParams
    param_grid_model = RandomForestClassificationParamGrid

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> RandomForestClassifier:
        kwargs = tree_estimator_parameters(estimator_kwargs, unlimited_depth=True)
        kwargs.setdefault("n_jobs", 1)
        return RandomForestClassifier(**kwargs)


class KNeighborsClassificationService(NumericAndCategoricalModelService):
    key = "classification.knn"
    display_name = "K-Nearest Neighbors Classifier"
    problem_kind = ProblemKind.CLASSIFICATION
    family = "Similarity based"
    guidance = "Classifies by nearby examples; works best when similar rows should share outcomes."
    recommendation_tier = 60
    params_model = KNeighborsClassificationParams
    param_grid_model = KNeighborsClassificationParamGrid
    scaler_for_numeric = True

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> KNeighborsClassifier:
        return KNeighborsClassifier(**estimator_kwargs)


class DecisionTreeClassificationService(NumericAndCategoricalModelService):
    key = "classification.decision_tree"
    display_name = "Decision Tree Classifier"
    problem_kind = ProblemKind.CLASSIFICATION
    family = "Tree model"
    guidance = "Explainable nonlinear baseline for simple branching business rules."
    recommendation_tier = 50
    params_model = DecisionTreeClassificationParams
    param_grid_model = DecisionTreeClassificationParamGrid

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> DecisionTreeClassifier:
        kwargs = tree_estimator_parameters(estimator_kwargs, unlimited_depth=True)
        return DecisionTreeClassifier(**kwargs)


class GradientBoostingClassificationService(NumericAndCategoricalModelService):
    key = "classification.gradient_boosting"
    display_name = "Gradient Boosting Classifier"
    problem_kind = ProblemKind.CLASSIFICATION
    family = "Boosted trees"
    guidance = "Strong nonlinear candidate for churn, conversion, and other tabular outcomes."
    recommendation_tier = 25
    params_model = GradientBoostingClassificationParams
    param_grid_model = GradientBoostingClassificationParamGrid

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> GradientBoostingClassifier:
        kwargs = tree_estimator_parameters(estimator_kwargs)
        return GradientBoostingClassifier(**kwargs)


class AdaBoostClassificationService(NumericAndCategoricalModelService):
    key = "classification.ada_boost"
    display_name = "AdaBoost Classifier"
    problem_kind = ProblemKind.CLASSIFICATION
    family = "Boosted trees"
    guidance = "Combines small trees to focus on rows previous trees misclassified."
    recommendation_tier = 45
    params_model = AdaBoostClassificationParams
    param_grid_model = AdaBoostClassificationParamGrid

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> AdaBoostClassifier:
        kwargs = dict(estimator_kwargs)
        estimator_max_depth = int(kwargs.pop("estimator_max_depth", 1))
        kwargs.setdefault(
            "estimator",
            DecisionTreeClassifier(max_depth=estimator_max_depth, random_state=42),
        )
        kwargs.setdefault("random_state", 42)
        return AdaBoostClassifier(**kwargs)

    @classmethod
    def _build_param_grid(cls, param_grid_model: BaseModel) -> dict[str, list[Any]]:
        return adaboost_parameter_grid(param_grid_model)


class XGBoostClassificationService(NumericAndCategoricalModelService):
    key = "classification.xgboost"
    display_name = "XGBoost Classifier"
    problem_kind = ProblemKind.CLASSIFICATION
    family = "Boosted trees"
    guidance = "High-capacity boosted tree classifier for nonlinear churn and conversion patterns."
    recommendation_tier = 28
    params_model = XGBoostClassificationParams
    param_grid_model = XGBoostClassificationParamGrid

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> Any:
        kwargs = dict(estimator_kwargs)
        kwargs.setdefault("eval_metric", "logloss")
        kwargs.setdefault("random_state", 42)
        kwargs.setdefault("n_jobs", 1)
        return LabelEncodedXGBClassifier(**kwargs)


class LightGBMClassificationService(NumericAndCategoricalModelService):
    key = "classification.lightgbm"
    display_name = "LightGBM Classifier"
    problem_kind = ProblemKind.CLASSIFICATION
    family = "Boosted trees"
    guidance = "Fast boosted tree classifier for larger tabular classification datasets."
    recommendation_tier = 27
    params_model = LightGBMClassificationParams
    param_grid_model = LightGBMClassificationParamGrid

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> Any:
        from lightgbm import LGBMClassifier

        kwargs = dict(estimator_kwargs)
        kwargs.setdefault("random_state", 42)
        kwargs.setdefault("n_jobs", 1)
        kwargs.setdefault("verbose", -1)
        kwargs.setdefault("verbosity", -1)
        return LGBMClassifier(**kwargs)


class ExtraTreesClassificationService(NumericAndCategoricalModelService):
    key = "classification.extra_trees"
    display_name = "Extra Trees Classifier"
    problem_kind = ProblemKind.CLASSIFICATION
    family = "Tree ensemble"
    guidance = "Randomized tree ensemble for robust nonlinear classification with less tuning pressure."
    recommendation_tier = 36
    params_model = ExtraTreesClassificationParams
    param_grid_model = ExtraTreesClassificationParamGrid

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> ExtraTreesClassifier:
        kwargs = tree_estimator_parameters(estimator_kwargs, unlimited_depth=True)
        kwargs.setdefault("n_jobs", 1)
        return ExtraTreesClassifier(**kwargs)


class HistGradientBoostingClassificationService(NumericAndCategoricalModelService):
    key = "classification.hist_gradient_boosting"
    display_name = "Histogram Gradient Boosting Classifier"
    problem_kind = ProblemKind.CLASSIFICATION
    family = "Boosted trees"
    guidance = "Efficient boosted tree classifier for larger tabular datasets."
    recommendation_tier = 29
    params_model = HistGradientBoostingClassificationParams
    param_grid_model = HistGradientBoostingClassificationParamGrid
    dense_preprocessing = True

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> HistGradientBoostingClassifier:
        kwargs = dict(estimator_kwargs)
        if kwargs.get("max_depth") == 0:
            kwargs["max_depth"] = None
        kwargs.setdefault("random_state", 42)
        return HistGradientBoostingClassifier(**kwargs)


class SVCClassificationService(NumericAndCategoricalModelService):
    key = "classification.svc"
    display_name = "Support Vector Classifier"
    problem_kind = ProblemKind.CLASSIFICATION
    family = "Margin based"
    guidance = "Flexible classifier for smaller datasets where class boundaries may be curved."
    recommendation_tier = 65
    params_model = SVCClassificationParams
    param_grid_model = SVCClassificationParamGrid
    scaler_for_numeric = True

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> SVC:
        kwargs = dict(estimator_kwargs)
        kwargs.setdefault("probability", True)
        kwargs.setdefault("random_state", 42)
        return SVC(**kwargs)


class CalibratedLinearSVCClassificationService(NumericAndCategoricalModelService):
    key = "classification.linear_svc_calibrated"
    display_name = "Calibrated Linear SVC"
    problem_kind = ProblemKind.CLASSIFICATION
    family = "Margin based"
    guidance = "Linear support-vector classifier with calibrated probabilities for metric evidence."
    recommendation_tier = 55
    params_model = CalibratedLinearSVCClassificationParams
    param_grid_model = CalibratedLinearSVCClassificationParamGrid
    scaler_for_numeric = True

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> CalibratedClassifierCV:
        kwargs = dict(estimator_kwargs)
        cv = int(kwargs.pop("cv", 2))
        estimator = LinearSVC(
            **kwargs,
            random_state=42,
        )
        return CalibratedClassifierCV(estimator=estimator, cv=cv)


class MLPClassificationService(NumericAndCategoricalModelService):
    key = "classification.mlp"
    display_name = "MLP Classifier"
    problem_kind = ProblemKind.CLASSIFICATION
    family = "Neural network"
    guidance = "Neural-network classifier for nonlinear patterns after simpler baselines are checked."
    recommendation_tier = 75
    params_model = MLPClassificationParams
    param_grid_model = MLPClassificationParamGrid
    scaler_for_numeric = True
    dense_preprocessing = True

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> MLPClassifier:
        kwargs = dict(estimator_kwargs)
        hidden_layer_size = int(kwargs.pop("hidden_layer_size", 64))
        kwargs.setdefault("hidden_layer_sizes", (hidden_layer_size,))
        kwargs.setdefault("random_state", 42)
        return MLPClassifier(**kwargs)

    @classmethod
    def _build_param_grid(cls, param_grid_model: BaseModel) -> dict[str, list[Any]]:
        payload = param_grid_model.model_dump(mode="json", by_alias=True)
        grid: dict[str, list[Any]] = {}
        for key, values in payload.items():
            if key == "hidden_layer_size":
                grid["model__hidden_layer_sizes"] = [(int(value),) for value in values]
            else:
                grid[f"model__{key}"] = list(values)
        return grid


class MultinomialNBClassificationService(NumericAndCategoricalModelService):
    key = "classification.multinomial_naive_bayes"
    display_name = "Multinomial Naive Bayes"
    problem_kind = ProblemKind.CLASSIFICATION
    family = "Probabilistic baseline"
    guidance = "Fast probabilistic classifier for count-like or non-negative feature tables."
    recommendation_tier = 68
    params_model = MultinomialNBClassificationParams
    param_grid_model = MultinomialNBClassificationParamGrid

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> MultinomialNB:
        return MultinomialNB(**estimator_kwargs)

    @classmethod
    def _build_preprocessor(cls) -> ColumnTransformer:
        numeric_transformer = Pipeline(
            steps=[
                ("imputer", SimpleImputer(strategy="median")),
                ("scaler", MinMaxScaler()),
            ]
        )
        categorical_transformer = Pipeline(
            steps=[
                ("imputer", SimpleImputer(strategy="most_frequent")),
                ("encoder", OneHotEncoder(handle_unknown="ignore")),
            ]
        )
        return ColumnTransformer(
            transformers=[
                ("numeric", numeric_transformer, cls._numeric_selector),
                ("categorical", categorical_transformer, cls._categorical_selector),
            ],
        )
