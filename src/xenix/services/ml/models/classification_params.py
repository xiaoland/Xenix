"""Parameter and search-space schemas for the model registry."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class LogisticRegressionParams(BaseModel):
    c: float = Field(default=1.0, gt=0.0, alias="C", serialization_alias="C")
    max_iter: int = Field(default=2000, ge=100, le=10000)


class LogisticRegressionParamGrid(BaseModel):
    c: list[float] = Field(
        default=[0.01, 0.1, 1.0, 10.0, 100.0],
        min_length=1,
        alias="C",
        serialization_alias="C",
    )
    max_iter: list[int] = Field(default=[2000, 5000, 8000], min_length=1)


class NaiveBayesClassificationParams(BaseModel):
    var_smoothing: float = Field(default=1e-9, gt=0.0)


class NaiveBayesClassificationParamGrid(BaseModel):
    var_smoothing: list[float] = Field(default=[1e-12, 1e-10, 1e-9, 1e-8, 1e-6], min_length=1)


class KNeighborsClassificationParams(BaseModel):
    n_neighbors: int = Field(default=5, ge=1, le=100)
    weights: Literal["uniform", "distance"] = Field(default="uniform")
    p: Literal[1, 2] = Field(default=2)


class KNeighborsClassificationParamGrid(BaseModel):
    n_neighbors: list[int] = Field(default=[3, 5, 7], min_length=1)
    weights: list[Literal["uniform", "distance"]] = Field(default=["uniform", "distance"], min_length=1)
    p: list[Literal[1, 2]] = Field(default=[1, 2], min_length=1)


class RandomForestClassificationParams(BaseModel):
    n_estimators: int = Field(default=200, ge=10, le=1000)
    max_depth: int | None = Field(default=None, ge=1)
    max_features: Literal["all", "sqrt", "log2"] = Field(default="sqrt")


class RandomForestClassificationParamGrid(BaseModel):
    n_estimators: list[int] = Field(default=[100, 200, 300], min_length=1)
    max_depth: list[int] = Field(default=[0, 5, 10, 15], min_length=1)
    max_features: list[Literal["all", "sqrt", "log2"]] = Field(
        default=["all", "sqrt", "log2"],
        min_length=1,
    )


class DecisionTreeClassificationParams(BaseModel):
    max_depth: int | None = Field(default=None, ge=1)
    min_samples_split: int = Field(default=2, ge=2, le=50)
    min_samples_leaf: int = Field(default=1, ge=1, le=50)
    max_features: Literal["all", "sqrt", "log2"] = Field(default="all")


class DecisionTreeClassificationParamGrid(BaseModel):
    max_depth: list[int] = Field(default=[0, 5, 10, 15], min_length=1)
    min_samples_split: list[int] = Field(default=[2, 5, 10], min_length=1)
    min_samples_leaf: list[int] = Field(default=[1, 2, 4], min_length=1)
    max_features: list[Literal["all", "sqrt", "log2"]] = Field(
        default=["all", "sqrt", "log2"],
        min_length=1,
    )


class GradientBoostingClassificationParams(BaseModel):
    n_estimators: int = Field(default=100, ge=10, le=1000)
    learning_rate: float = Field(default=0.1, gt=0.0, le=1.0)
    max_depth: int = Field(default=3, ge=1, le=20)
    min_samples_split: int = Field(default=2, ge=2, le=50)
    min_samples_leaf: int = Field(default=1, ge=1, le=50)
    subsample: float = Field(default=1.0, gt=0.0, le=1.0)
    max_features: Literal["all", "sqrt", "log2"] = Field(default="all")


class GradientBoostingClassificationParamGrid(BaseModel):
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


class AdaBoostClassificationParams(BaseModel):
    n_estimators: int = Field(default=100, ge=10, le=1000)
    learning_rate: float = Field(default=0.1, gt=0.0, le=2.0)
    estimator_max_depth: int = Field(default=1, ge=1, le=20)


class AdaBoostClassificationParamGrid(BaseModel):
    n_estimators: list[int] = Field(default=[50, 100, 200], min_length=1)
    learning_rate: list[float] = Field(default=[0.01, 0.1, 0.5, 1.0], min_length=1)
    estimator_max_depth: list[int] = Field(default=[1, 2, 3], min_length=1)


class XGBoostClassificationParams(BaseModel):
    n_estimators: int = Field(default=200, ge=10, le=1000)
    learning_rate: float = Field(default=0.1, gt=0.0, le=1.0)
    max_depth: int = Field(default=3, ge=1, le=20)
    min_child_weight: float = Field(default=1.0, ge=0.0)
    subsample: float = Field(default=1.0, gt=0.0, le=1.0)
    colsample_bytree: float = Field(default=1.0, gt=0.0, le=1.0)
    reg_lambda: float = Field(default=1.0, ge=0.0)


class XGBoostClassificationParamGrid(BaseModel):
    n_estimators: list[int] = Field(default=[100, 200], min_length=1)
    learning_rate: list[float] = Field(default=[0.05, 0.1], min_length=1)
    max_depth: list[int] = Field(default=[3, 5], min_length=1)
    min_child_weight: list[float] = Field(default=[1.0, 3.0], min_length=1)
    subsample: list[float] = Field(default=[0.8, 1.0], min_length=1)
    colsample_bytree: list[float] = Field(default=[0.8, 1.0], min_length=1)
    reg_lambda: list[float] = Field(default=[1.0, 2.0], min_length=1)


class LightGBMClassificationParams(BaseModel):
    n_estimators: int = Field(default=200, ge=10, le=1000)
    learning_rate: float = Field(default=0.1, gt=0.0, le=1.0)
    max_depth: int = Field(default=-1, ge=-1, le=20)
    num_leaves: int = Field(default=31, ge=2, le=255)
    min_child_samples: int = Field(default=20, ge=1, le=200)
    subsample: float = Field(default=1.0, gt=0.0, le=1.0)
    colsample_bytree: float = Field(default=1.0, gt=0.0, le=1.0)


class LightGBMClassificationParamGrid(BaseModel):
    n_estimators: list[int] = Field(default=[100, 200], min_length=1)
    max_depth: list[int] = Field(default=[-1, 5, 10], min_length=1)


class ExtraTreesClassificationParams(BaseModel):
    n_estimators: int = Field(default=200, ge=10, le=1000)
    max_depth: int | None = Field(default=None, ge=1)
    min_samples_split: int = Field(default=2, ge=2, le=50)
    min_samples_leaf: int = Field(default=1, ge=1, le=50)
    max_features: Literal["all", "sqrt", "log2"] = Field(default="sqrt")


class ExtraTreesClassificationParamGrid(BaseModel):
    n_estimators: list[int] = Field(default=[100, 200, 300], min_length=1)
    max_depth: list[int] = Field(default=[0, 5, 10, 15], min_length=1)
    min_samples_split: list[int] = Field(default=[2, 5, 10], min_length=1)
    min_samples_leaf: list[int] = Field(default=[1, 2, 4], min_length=1)
    max_features: list[Literal["all", "sqrt", "log2"]] = Field(default=["all", "sqrt", "log2"], min_length=1)


class HistGradientBoostingClassificationParams(BaseModel):
    max_iter: int = Field(default=100, ge=10, le=1000)
    learning_rate: float = Field(default=0.1, gt=0.0, le=1.0)
    max_leaf_nodes: int = Field(default=31, ge=2, le=255)
    max_depth: int | None = Field(default=None, ge=1)
    min_samples_leaf: int = Field(default=20, ge=1, le=200)
    l2_regularization: float = Field(default=0.0, ge=0.0)


class HistGradientBoostingClassificationParamGrid(BaseModel):
    max_iter: list[int] = Field(default=[100, 200], min_length=1)
    learning_rate: list[float] = Field(default=[0.05, 0.1], min_length=1)
    max_leaf_nodes: list[int] = Field(default=[15, 31, 63], min_length=1)
    max_depth: list[int] = Field(default=[0, 5, 10], min_length=1)
    min_samples_leaf: list[int] = Field(default=[10, 20, 40], min_length=1)
    l2_regularization: list[float] = Field(default=[0.0, 0.1], min_length=1)


class SVCClassificationParams(BaseModel):
    c: float = Field(default=1.0, gt=0.0, alias="C", serialization_alias="C")
    kernel: Literal["rbf", "linear", "poly", "sigmoid"] = Field(default="rbf")
    gamma: Literal["scale", "auto"] = Field(default="scale")
    degree: int = Field(default=3, ge=2, le=5)
    max_iter: int = Field(default=-1, ge=-1, le=100000)


class SVCClassificationParamGrid(BaseModel):
    c: list[float] = Field(default=[0.1, 1.0, 10.0], min_length=1, alias="C", serialization_alias="C")
    kernel: list[Literal["rbf", "linear"]] = Field(default=["rbf", "linear"], min_length=1)
    gamma: list[Literal["scale", "auto"]] = Field(default=["scale"], min_length=1)


class CalibratedLinearSVCClassificationParams(BaseModel):
    c: float = Field(default=1.0, gt=0.0, alias="C", serialization_alias="C")
    max_iter: int = Field(default=5000, ge=100, le=100000)
    cv: int = Field(default=2, ge=2, le=5)


class CalibratedLinearSVCClassificationParamGrid(BaseModel):
    c: list[float] = Field(default=[0.1, 1.0, 10.0], min_length=1, alias="C", serialization_alias="C")
    max_iter: list[int] = Field(default=[3000, 5000], min_length=1)


class MLPClassificationParams(BaseModel):
    hidden_layer_size: int = Field(default=64, ge=4, le=512)
    activation: Literal["relu", "tanh", "logistic"] = Field(default="relu")
    alpha: float = Field(default=0.0001, ge=0.0)
    learning_rate_init: float = Field(default=0.001, gt=0.0, le=1.0)
    max_iter: int = Field(default=500, ge=100, le=5000)


class MLPClassificationParamGrid(BaseModel):
    hidden_layer_size: list[int] = Field(default=[32, 64, 128], min_length=1)
    activation: list[Literal["relu", "tanh"]] = Field(default=["relu", "tanh"], min_length=1)
    alpha: list[float] = Field(default=[0.0001, 0.001], min_length=1)
    learning_rate_init: list[float] = Field(default=[0.001, 0.01], min_length=1)


class MultinomialNBClassificationParams(BaseModel):
    alpha: float = Field(default=1.0, ge=0.0)
    fit_prior: bool = Field(default=True)


class MultinomialNBClassificationParamGrid(BaseModel):
    alpha: list[float] = Field(default=[0.1, 1.0, 10.0], min_length=1)
    fit_prior: list[bool] = Field(default=[True, False], min_length=1)
