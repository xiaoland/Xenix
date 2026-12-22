"""Parameter and search-space schemas for the model registry."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class LinearRegressionParams(BaseModel):
    fit_intercept: bool = Field(default=True, description="Whether to calculate the intercept.")


class RidgeParams(BaseModel):
    alpha: float = Field(default=1.0, ge=0.0001, description="L2 regularization strength.")
    fit_intercept: bool = Field(default=True, description="Whether to calculate the intercept.")


class RidgeParamGrid(BaseModel):
    alpha: list[float] = Field(
        default=[0.0001, 0.001, 0.01, 0.1, 1.0, 10.0, 100.0],
        min_length=1,
        description="Candidate alpha values.",
    )
    fit_intercept: list[bool] = Field(
        default=[True, False],
        min_length=1,
        description="Candidate fit_intercept values.",
    )


class LassoParams(BaseModel):
    alpha: float = Field(default=1.0, ge=0.0001, description="L1 regularization strength.")
    fit_intercept: bool = Field(default=True, description="Whether to calculate the intercept.")


class LassoParamGrid(BaseModel):
    alpha: list[float] = Field(
        default=[0.0001, 0.001, 0.01, 0.1, 1.0, 10.0, 100.0],
        min_length=1,
        description="Candidate alpha values.",
    )
    fit_intercept: list[bool] = Field(
        default=[True, False],
        min_length=1,
        description="Candidate fit_intercept values.",
    )


class ElasticNetParams(BaseModel):
    alpha: float = Field(default=1.0, ge=0.0001, description="Regularization strength.")
    l1_ratio: float = Field(default=0.5, ge=0.0, le=1.0, description="Balance between L1 and L2 regularization.")
    fit_intercept: bool = Field(default=True, description="Whether to calculate the intercept.")
    max_iter: int = Field(default=5000, ge=100, le=100000)


class ElasticNetParamGrid(BaseModel):
    alpha: list[float] = Field(default=[0.001, 0.01, 0.1, 1.0, 10.0], min_length=1)
    l1_ratio: list[float] = Field(default=[0.1, 0.5, 0.9], min_length=1)
    fit_intercept: list[bool] = Field(default=[True, False], min_length=1)
    max_iter: list[int] = Field(default=[5000], min_length=1)


class BayesianRidgeParams(BaseModel):
    alpha_1: float = Field(default=1e-6, gt=0.0, description="Gamma prior shape for alpha.")
    alpha_2: float = Field(default=1e-6, gt=0.0, description="Gamma prior inverse scale for alpha.")
    lambda_1: float = Field(default=1e-6, gt=0.0, description="Gamma prior shape for lambda.")
    lambda_2: float = Field(default=1e-6, gt=0.0, description="Gamma prior inverse scale for lambda.")
    max_iter: int = Field(default=300, ge=10, le=10000)


class BayesianRidgeParamGrid(BaseModel):
    alpha_1: list[float] = Field(default=[1e-6, 1e-4], min_length=1)
    alpha_2: list[float] = Field(default=[1e-6, 1e-4], min_length=1)
    lambda_1: list[float] = Field(default=[1e-6, 1e-4], min_length=1)
    lambda_2: list[float] = Field(default=[1e-6, 1e-4], min_length=1)
    max_iter: list[int] = Field(default=[300], min_length=1)


class KNeighborsRegressionParams(BaseModel):
    n_neighbors: int = Field(default=5, ge=1, le=100)
    weights: Literal["uniform", "distance"] = Field(default="uniform")
    p: Literal[1, 2] = Field(default=2)


class KNeighborsRegressionParamGrid(BaseModel):
    n_neighbors: list[int] = Field(default=[3, 5, 7], min_length=1)
    weights: list[Literal["uniform", "distance"]] = Field(default=["uniform", "distance"], min_length=1)
    p: list[Literal[1, 2]] = Field(default=[1, 2], min_length=1)


class RandomForestRegressionParams(BaseModel):
    n_estimators: int = Field(default=200, ge=10, le=1000)
    max_depth: int | None = Field(default=None, ge=1)
    min_samples_split: int = Field(default=2, ge=2, le=50)
    min_samples_leaf: int = Field(default=1, ge=1, le=50)
    max_features: Literal["all", "sqrt", "log2"] = Field(default="sqrt")


class RandomForestRegressionParamGrid(BaseModel):
    n_estimators: list[int] = Field(default=[100, 200, 300], min_length=1)
    max_depth: list[int] = Field(default=[0, 5, 10, 15], min_length=1)
    min_samples_split: list[int] = Field(default=[2, 5, 10], min_length=1)
    min_samples_leaf: list[int] = Field(default=[1, 2, 4], min_length=1)
    max_features: list[Literal["all", "sqrt", "log2"]] = Field(
        default=["all", "sqrt", "log2"],
        min_length=1,
    )


class DecisionTreeRegressionParams(BaseModel):
    max_depth: int | None = Field(default=None, ge=1)
    min_samples_split: int = Field(default=2, ge=2, le=50)
    min_samples_leaf: int = Field(default=1, ge=1, le=50)
    max_features: Literal["all", "sqrt", "log2"] = Field(default="all")


class DecisionTreeRegressionParamGrid(BaseModel):
    max_depth: list[int] = Field(default=[0, 5, 10, 15], min_length=1)
    min_samples_split: list[int] = Field(default=[2, 5, 10], min_length=1)
    min_samples_leaf: list[int] = Field(default=[1, 2, 4], min_length=1)
    max_features: list[Literal["all", "sqrt", "log2"]] = Field(
        default=["all", "sqrt", "log2"],
        min_length=1,
    )


class GradientBoostingRegressionParams(BaseModel):
    n_estimators: int = Field(default=100, ge=10, le=1000)
    learning_rate: float = Field(default=0.1, gt=0.0, le=1.0)
    max_depth: int = Field(default=3, ge=1, le=20)
    min_samples_split: int = Field(default=2, ge=2, le=50)
    min_samples_leaf: int = Field(default=1, ge=1, le=50)
    subsample: float = Field(default=1.0, gt=0.0, le=1.0)
    max_features: Literal["all", "sqrt", "log2"] = Field(default="all")


class GradientBoostingRegressionParamGrid(BaseModel):
    n_estimators: list[int] = Field(default=[50, 100, 200], min_length=1)
    learning_rate: list[float] = Field(default=[0.01, 0.05, 0.1, 0.2], min_length=1)
    max_depth: list[int] = Field(default=[2, 3, 5], min_length=1)
    min_samples_split: list[int] = Field(default=[2, 5, 10], min_length=1)
    min_samples_leaf: list[int] = Field(default=[1, 2, 4], min_length=1)
    subsample: list[float] = Field(default=[0.8, 1.0], min_length=1)
    max_features: list[Literal["all", "sqrt", "log2"]] = Field(
        default=["all", "sqrt", "log2"],
        min_length=1,
    )


class AdaBoostRegressionParams(BaseModel):
    n_estimators: int = Field(default=100, ge=10, le=1000)
    learning_rate: float = Field(default=0.1, gt=0.0, le=2.0)
    loss: Literal["linear", "square", "exponential"] = Field(default="linear")
    estimator_max_depth: int = Field(default=3, ge=1, le=20)


class AdaBoostRegressionParamGrid(BaseModel):
    n_estimators: list[int] = Field(default=[50, 100, 200], min_length=1)
    learning_rate: list[float] = Field(default=[0.01, 0.1, 0.5], min_length=1)
    loss: list[Literal["linear", "square", "exponential"]] = Field(
        default=["linear", "square", "exponential"],
        min_length=1,
    )
    estimator_max_depth: list[int] = Field(default=[2, 3, 4], min_length=1)


class XGBoostRegressionParams(BaseModel):
    n_estimators: int = Field(default=200, ge=10, le=1000)
    learning_rate: float = Field(default=0.1, gt=0.0, le=1.0)
    max_depth: int = Field(default=3, ge=1, le=20)
    subsample: float = Field(default=1.0, gt=0.0, le=1.0)
    colsample_bytree: float = Field(default=1.0, gt=0.0, le=1.0)
    reg_lambda: float = Field(default=1.0, ge=0.0)


class XGBoostRegressionParamGrid(BaseModel):
    n_estimators: list[int] = Field(default=[100, 200, 300], min_length=1)
    learning_rate: list[float] = Field(default=[0.01, 0.05, 0.1, 0.2], min_length=1)
    max_depth: list[int] = Field(default=[3, 4, 5], min_length=1)
    subsample: list[float] = Field(default=[0.8, 1.0], min_length=1)
    colsample_bytree: list[float] = Field(default=[0.8, 1.0], min_length=1)
    reg_lambda: list[float] = Field(default=[1.0, 5.0, 10.0], min_length=1)


class LightGBMRegressionParams(BaseModel):
    n_estimators: int = Field(default=200, ge=10, le=1000)
    learning_rate: float = Field(default=0.1, gt=0.0, le=1.0)
    max_depth: int = Field(default=-1, ge=-1, le=20)
    num_leaves: int = Field(default=31, ge=2, le=255)
    subsample: float = Field(default=1.0, gt=0.0, le=1.0)
    colsample_bytree: float = Field(default=1.0, gt=0.0, le=1.0)


class LightGBMRegressionParamGrid(BaseModel):
    n_estimators: list[int] = Field(default=[100, 200, 300], min_length=1)
    learning_rate: list[float] = Field(default=[0.01, 0.05, 0.1], min_length=1)
    max_depth: list[int] = Field(default=[-1, 3, 5, 7], min_length=1)
    num_leaves: list[int] = Field(default=[15, 31, 63], min_length=1)
    subsample: list[float] = Field(default=[0.8, 1.0], min_length=1)
    colsample_bytree: list[float] = Field(default=[0.8, 1.0], min_length=1)


class HistGradientBoostingRegressionParams(BaseModel):
    max_iter: int = Field(default=100, ge=10, le=1000)
    learning_rate: float = Field(default=0.1, gt=0.0, le=1.0)
    max_leaf_nodes: int = Field(default=31, ge=2, le=255)
    max_depth: int | None = Field(default=None, ge=1)
    min_samples_leaf: int = Field(default=20, ge=1, le=200)
    l2_regularization: float = Field(default=0.0, ge=0.0)


class HistGradientBoostingRegressionParamGrid(BaseModel):
    max_iter: list[int] = Field(default=[100, 200], min_length=1)
    learning_rate: list[float] = Field(default=[0.05, 0.1], min_length=1)
    max_leaf_nodes: list[int] = Field(default=[15, 31, 63], min_length=1)
    max_depth: list[int] = Field(default=[0, 5, 10], min_length=1)
    min_samples_leaf: list[int] = Field(default=[10, 20, 40], min_length=1)
    l2_regularization: list[float] = Field(default=[0.0, 0.1], min_length=1)


class SVRRegressionParams(BaseModel):
    c: float = Field(default=1.0, gt=0.0, alias="C", serialization_alias="C")
    kernel: Literal["rbf", "linear", "poly", "sigmoid"] = Field(default="rbf")
    gamma: Literal["scale", "auto"] = Field(default="scale")
    epsilon: float = Field(default=0.1, ge=0.0)
    degree: int = Field(default=3, ge=2, le=5)
    max_iter: int = Field(default=-1, ge=-1, le=100000)


class SVRRegressionParamGrid(BaseModel):
    c: list[float] = Field(default=[0.1, 1.0, 10.0], min_length=1, alias="C", serialization_alias="C")
    kernel: list[Literal["rbf", "linear"]] = Field(default=["rbf", "linear"], min_length=1)
    gamma: list[Literal["scale", "auto"]] = Field(default=["scale"], min_length=1)
    epsilon: list[float] = Field(default=[0.05, 0.1, 0.2], min_length=1)


class MLPRegressionParams(BaseModel):
    hidden_layer_size: int = Field(default=64, ge=4, le=512)
    activation: Literal["relu", "tanh", "logistic"] = Field(default="relu")
    alpha: float = Field(default=0.0001, ge=0.0)
    learning_rate_init: float = Field(default=0.001, gt=0.0, le=1.0)
    max_iter: int = Field(default=500, ge=100, le=5000)


class MLPRegressionParamGrid(BaseModel):
    hidden_layer_size: list[int] = Field(default=[32, 64, 128], min_length=1)
    activation: list[Literal["relu", "tanh"]] = Field(default=["relu", "tanh"], min_length=1)
    alpha: list[float] = Field(default=[0.0001, 0.001], min_length=1)
    learning_rate_init: list[float] = Field(default=[0.001, 0.01], min_length=1)


class PolynomialRegressionParams(BaseModel):
    degree: int = Field(default=2, ge=1, le=4)
    fit_intercept: bool = Field(default=True, description="Whether to calculate the intercept.")


class PolynomialRegressionParamGrid(BaseModel):
    degree: list[int] = Field(default=[1, 2, 3], min_length=1)
    fit_intercept: list[bool] = Field(default=[True, False], min_length=1)
