from __future__ import annotations

from typing import Any

from pydantic import BaseModel
from sklearn.ensemble import AdaBoostRegressor, GradientBoostingRegressor, HistGradientBoostingRegressor, RandomForestRegressor
from sklearn.linear_model import BayesianRidge, ElasticNet, Lasso, LinearRegression, Ridge
from sklearn.neural_network import MLPRegressor
from sklearn.neighbors import KNeighborsRegressor
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import PolynomialFeatures
from sklearn.svm import SVR
from sklearn.tree import DecisionTreeRegressor

from ...storage.models import ProblemKind
from ._tree_parameters import adaboost_parameter_grid, tree_estimator_parameters
from .base import BooleanGridModel, NumericAndCategoricalModelService

from .regression_params import (
    AdaBoostRegressionParamGrid as AdaBoostRegressionParamGrid,
    AdaBoostRegressionParams as AdaBoostRegressionParams,
    BayesianRidgeParamGrid as BayesianRidgeParamGrid,
    BayesianRidgeParams as BayesianRidgeParams,
    DecisionTreeRegressionParamGrid as DecisionTreeRegressionParamGrid,
    DecisionTreeRegressionParams as DecisionTreeRegressionParams,
    ElasticNetParamGrid as ElasticNetParamGrid,
    ElasticNetParams as ElasticNetParams,
    GradientBoostingRegressionParamGrid as GradientBoostingRegressionParamGrid,
    GradientBoostingRegressionParams as GradientBoostingRegressionParams,
    HistGradientBoostingRegressionParamGrid as HistGradientBoostingRegressionParamGrid,
    HistGradientBoostingRegressionParams as HistGradientBoostingRegressionParams,
    KNeighborsRegressionParamGrid as KNeighborsRegressionParamGrid,
    KNeighborsRegressionParams as KNeighborsRegressionParams,
    LassoParamGrid as LassoParamGrid,
    LassoParams as LassoParams,
    LightGBMRegressionParamGrid as LightGBMRegressionParamGrid,
    LightGBMRegressionParams as LightGBMRegressionParams,
    LinearRegressionParams as LinearRegressionParams,
    MLPRegressionParamGrid as MLPRegressionParamGrid,
    MLPRegressionParams as MLPRegressionParams,
    PolynomialRegressionParamGrid as PolynomialRegressionParamGrid,
    PolynomialRegressionParams as PolynomialRegressionParams,
    RandomForestRegressionParamGrid as RandomForestRegressionParamGrid,
    RandomForestRegressionParams as RandomForestRegressionParams,
    RidgeParamGrid as RidgeParamGrid,
    RidgeParams as RidgeParams,
    SVRRegressionParamGrid as SVRRegressionParamGrid,
    SVRRegressionParams as SVRRegressionParams,
    XGBoostRegressionParamGrid as XGBoostRegressionParamGrid,
    XGBoostRegressionParams as XGBoostRegressionParams,
)

class LinearRegressionService(NumericAndCategoricalModelService):
    key = "regression.linear"
    display_name = "Linear Regression"
    problem_kind = ProblemKind.REGRESSION
    family = "Linear baseline"
    guidance = "Fast baseline for mostly linear numeric relationships."
    recommendation_tier = 10
    params_model = LinearRegressionParams
    param_grid_model = BooleanGridModel
    scaler_for_numeric = True

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> LinearRegression:
        return LinearRegression(**estimator_kwargs)


class LassoRegressionService(NumericAndCategoricalModelService):
    key = "regression.lasso"
    display_name = "Lasso Regression"
    problem_kind = ProblemKind.REGRESSION
    family = "Regularized linear"
    guidance = "Shrinks weaker signals and can make wide feature sets easier to interpret."
    recommendation_tier = 30
    params_model = LassoParams
    param_grid_model = LassoParamGrid
    scaler_for_numeric = True

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> Lasso:
        kwargs = dict(estimator_kwargs)
        kwargs.setdefault("max_iter", 5000)
        return Lasso(**kwargs)


class ElasticNetRegressionService(NumericAndCategoricalModelService):
    key = "regression.elastic_net"
    display_name = "ElasticNet Regression"
    problem_kind = ProblemKind.REGRESSION
    family = "Regularized linear"
    guidance = "Balances Ridge and Lasso regularization for wide or correlated feature sets."
    recommendation_tier = 32
    params_model = ElasticNetParams
    param_grid_model = ElasticNetParamGrid
    scaler_for_numeric = True

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> ElasticNet:
        kwargs = dict(estimator_kwargs)
        kwargs.setdefault("random_state", 42)
        return ElasticNet(**kwargs)


class BayesianRidgeRegressionService(NumericAndCategoricalModelService):
    key = "regression.bayesian_ridge"
    display_name = "Bayesian Ridge Regression"
    problem_kind = ProblemKind.REGRESSION
    family = "Regularized linear"
    guidance = "Stable regularized linear model for smaller datasets or correlated inputs."
    recommendation_tier = 15
    params_model = BayesianRidgeParams
    param_grid_model = BayesianRidgeParamGrid
    scaler_for_numeric = True
    dense_preprocessing = True

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> BayesianRidge:
        return BayesianRidge(**estimator_kwargs)


class RidgeRegressionService(NumericAndCategoricalModelService):
    key = "regression.ridge"
    display_name = "Ridge Regression"
    problem_kind = ProblemKind.REGRESSION
    family = "Regularized linear"
    guidance = "Stabilizes linear regression when input columns move together."
    recommendation_tier = 20
    params_model = RidgeParams
    param_grid_model = RidgeParamGrid
    scaler_for_numeric = True

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> Ridge:
        return Ridge(**estimator_kwargs)


class RandomForestRegressionService(NumericAndCategoricalModelService):
    key = "regression.random_forest"
    display_name = "Random Forest Regressor"
    problem_kind = ProblemKind.REGRESSION
    family = "Tree ensemble"
    guidance = "Robust nonlinear benchmark for mixed business tables."
    recommendation_tier = 35
    params_model = RandomForestRegressionParams
    param_grid_model = RandomForestRegressionParamGrid

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> RandomForestRegressor:
        kwargs = tree_estimator_parameters(estimator_kwargs, unlimited_depth=True)
        kwargs.setdefault("n_jobs", 1)
        return RandomForestRegressor(**kwargs)


class KNeighborsRegressionService(NumericAndCategoricalModelService):
    key = "regression.knn"
    display_name = "K-Nearest Neighbors Regressor"
    problem_kind = ProblemKind.REGRESSION
    family = "Similarity based"
    guidance = "Predicts from nearby rows; works best when numeric inputs share comparable scale."
    recommendation_tier = 60
    params_model = KNeighborsRegressionParams
    param_grid_model = KNeighborsRegressionParamGrid
    scaler_for_numeric = True

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> KNeighborsRegressor:
        return KNeighborsRegressor(**estimator_kwargs)


class DecisionTreeRegressionService(NumericAndCategoricalModelService):
    key = "regression.decision_tree"
    display_name = "Decision Tree Regressor"
    problem_kind = ProblemKind.REGRESSION
    family = "Tree model"
    guidance = "Explainable nonlinear baseline that can overfit small datasets."
    recommendation_tier = 50
    params_model = DecisionTreeRegressionParams
    param_grid_model = DecisionTreeRegressionParamGrid

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> DecisionTreeRegressor:
        kwargs = tree_estimator_parameters(estimator_kwargs, unlimited_depth=True)
        return DecisionTreeRegressor(**kwargs)


class GradientBoostingRegressionService(NumericAndCategoricalModelService):
    key = "regression.gradient_boosting"
    display_name = "Gradient Boosting Regressor"
    problem_kind = ProblemKind.REGRESSION
    family = "Boosted trees"
    guidance = "Strong nonlinear candidate for tabular demand and value prediction."
    recommendation_tier = 25
    params_model = GradientBoostingRegressionParams
    param_grid_model = GradientBoostingRegressionParamGrid

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> GradientBoostingRegressor:
        kwargs = tree_estimator_parameters(estimator_kwargs)
        return GradientBoostingRegressor(**kwargs)


class AdaBoostRegressionService(NumericAndCategoricalModelService):
    key = "regression.ada_boost"
    display_name = "AdaBoost Regressor"
    problem_kind = ProblemKind.REGRESSION
    family = "Boosted trees"
    guidance = "Builds a sequence of small trees to improve difficult rows."
    recommendation_tier = 45
    params_model = AdaBoostRegressionParams
    param_grid_model = AdaBoostRegressionParamGrid

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> AdaBoostRegressor:
        kwargs = dict(estimator_kwargs)
        estimator_max_depth = int(kwargs.pop("estimator_max_depth", 3))
        kwargs.setdefault(
            "estimator",
            DecisionTreeRegressor(max_depth=estimator_max_depth, random_state=42),
        )
        kwargs.setdefault("random_state", 42)
        return AdaBoostRegressor(**kwargs)

    @classmethod
    def _build_param_grid(cls, param_grid_model: BaseModel) -> dict[str, list[Any]]:
        return adaboost_parameter_grid(param_grid_model)


class XGBoostRegressionService(NumericAndCategoricalModelService):
    key = "regression.xgboost"
    display_name = "XGBoost Regressor"
    problem_kind = ProblemKind.REGRESSION
    family = "Boosted trees"
    guidance = "High-capacity boosted tree model for nonlinear tabular regression."
    recommendation_tier = 28
    params_model = XGBoostRegressionParams
    param_grid_model = XGBoostRegressionParamGrid

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> Any:
        from xgboost import XGBRegressor

        kwargs = dict(estimator_kwargs)
        kwargs.setdefault("objective", "reg:squarederror")
        kwargs.setdefault("random_state", 42)
        kwargs.setdefault("n_jobs", 1)
        return XGBRegressor(**kwargs)


class LightGBMRegressionService(NumericAndCategoricalModelService):
    key = "regression.lightgbm"
    display_name = "LightGBM Regressor"
    problem_kind = ProblemKind.REGRESSION
    family = "Boosted trees"
    guidance = "Fast boosted tree model for larger tabular regression datasets."
    recommendation_tier = 27
    params_model = LightGBMRegressionParams
    param_grid_model = LightGBMRegressionParamGrid

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> Any:
        from lightgbm import LGBMRegressor

        kwargs = dict(estimator_kwargs)
        kwargs.setdefault("objective", "regression")
        kwargs.setdefault("random_state", 42)
        kwargs.setdefault("n_jobs", 1)
        kwargs.setdefault("verbose", -1)
        kwargs.setdefault("verbosity", -1)
        return LGBMRegressor(**kwargs)


class HistGradientBoostingRegressionService(NumericAndCategoricalModelService):
    key = "regression.hist_gradient_boosting"
    display_name = "Histogram Gradient Boosting Regressor"
    problem_kind = ProblemKind.REGRESSION
    family = "Boosted trees"
    guidance = "Efficient boosted tree regressor for larger tabular prediction tasks."
    recommendation_tier = 29
    params_model = HistGradientBoostingRegressionParams
    param_grid_model = HistGradientBoostingRegressionParamGrid
    dense_preprocessing = True

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> HistGradientBoostingRegressor:
        kwargs = dict(estimator_kwargs)
        if kwargs.get("max_depth") == 0:
            kwargs["max_depth"] = None
        kwargs.setdefault("random_state", 42)
        return HistGradientBoostingRegressor(**kwargs)


class SVRRegressionService(NumericAndCategoricalModelService):
    key = "regression.svr"
    display_name = "Support Vector Regressor"
    problem_kind = ProblemKind.REGRESSION
    family = "Margin based"
    guidance = "Flexible regression model for smaller datasets where relationships may be nonlinear."
    recommendation_tier = 65
    params_model = SVRRegressionParams
    param_grid_model = SVRRegressionParamGrid
    scaler_for_numeric = True

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> SVR:
        return SVR(**estimator_kwargs)


class MLPRegressionService(NumericAndCategoricalModelService):
    key = "regression.mlp"
    display_name = "MLP Regressor"
    problem_kind = ProblemKind.REGRESSION
    family = "Neural network"
    guidance = "Neural-network regressor for nonlinear patterns after simpler baselines are checked."
    recommendation_tier = 75
    params_model = MLPRegressionParams
    param_grid_model = MLPRegressionParamGrid
    scaler_for_numeric = True
    dense_preprocessing = True

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> MLPRegressor:
        kwargs = dict(estimator_kwargs)
        hidden_layer_size = int(kwargs.pop("hidden_layer_size", 64))
        kwargs.setdefault("hidden_layer_sizes", (hidden_layer_size,))
        kwargs.setdefault("random_state", 42)
        return MLPRegressor(**kwargs)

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


class PolynomialRegressionService(NumericAndCategoricalModelService):
    key = "regression.polynomial"
    display_name = "Polynomial Regression"
    problem_kind = ProblemKind.REGRESSION
    family = "Feature expansion"
    guidance = "Captures curved numeric relationships when a simple line underfits."
    recommendation_tier = 70
    params_model = PolynomialRegressionParams
    param_grid_model = PolynomialRegressionParamGrid
    scaler_for_numeric = True
    dense_preprocessing = True

    @classmethod
    def _build_pipeline(cls, **estimator_kwargs: Any) -> Pipeline:
        degree = int(estimator_kwargs.pop("degree", 2))
        fit_intercept = bool(estimator_kwargs.pop("fit_intercept", True))
        return Pipeline(
            steps=[
                ("preprocess", cls._build_preprocessor()),
                ("polynomial", PolynomialFeatures(degree=degree, include_bias=False)),
                ("model", LinearRegression(fit_intercept=fit_intercept)),
            ]
        )

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> LinearRegression:
        return LinearRegression(**estimator_kwargs)

    @classmethod
    def _build_param_grid(cls, param_grid_model: BaseModel) -> dict[str, list[Any]]:
        payload = param_grid_model.model_dump(mode="json", by_alias=True)
        grid: dict[str, list[Any]] = {}
        if "degree" in payload:
            grid["polynomial__degree"] = list(payload["degree"])
        if "fit_intercept" in payload:
            grid["model__fit_intercept"] = list(payload["fit_intercept"])
        return grid
