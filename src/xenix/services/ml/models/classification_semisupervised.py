from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field
from sklearn.linear_model import LogisticRegression

from ...storage.models import ProblemKind
from .base import EncodedSemiSupervisedClassifier, SemiSupervisedClassificationModelService


class LabelPropagationParams(BaseModel):
    kernel: Literal["rbf", "knn"] = Field(default="rbf")
    gamma: float = Field(default=20.0, gt=0.0)
    n_neighbors: int = Field(default=7, ge=1, le=100)
    max_iter: int = Field(default=1000, ge=10, le=10000)
    tol: float = Field(default=0.001, gt=0.0)


class LabelSpreadingParams(BaseModel):
    kernel: Literal["rbf", "knn"] = Field(default="rbf")
    gamma: float = Field(default=20.0, gt=0.0)
    n_neighbors: int = Field(default=7, ge=1, le=100)
    alpha: float = Field(default=0.2, gt=0.0, lt=1.0)
    max_iter: int = Field(default=1000, ge=10, le=10000)
    tol: float = Field(default=0.001, gt=0.0)


class SelfTrainingClassificationParams(BaseModel):
    threshold: float = Field(default=0.75, gt=0.0, lt=1.0)
    criterion: Literal["threshold", "k_best"] = Field(default="threshold")
    k_best: int = Field(default=10, ge=1, le=10000)
    max_iter: int = Field(default=10, ge=1, le=1000)
    c: float = Field(default=1.0, gt=0.0, alias="C", serialization_alias="C")
    estimator_max_iter: int = Field(default=2000, ge=100, le=10000)


class LabelPropagationClassifier(EncodedSemiSupervisedClassifier):
    def __init__(
        self,
        kernel: str = "rbf",
        gamma: float = 20.0,
        n_neighbors: int = 7,
        max_iter: int = 1000,
        tol: float = 0.001,
        n_jobs: int | None = 1,
    ) -> None:
        self.kernel = kernel
        self.gamma = gamma
        self.n_neighbors = n_neighbors
        self.max_iter = max_iter
        self.tol = tol
        self.n_jobs = n_jobs

    def _build_semisupervised_estimator(self) -> Any:
        from sklearn.semi_supervised import LabelPropagation

        return LabelPropagation(
            kernel=self.kernel,
            gamma=self.gamma,
            n_neighbors=self.n_neighbors,
            max_iter=self.max_iter,
            tol=self.tol,
            n_jobs=self.n_jobs,
        )


class LabelSpreadingClassifier(EncodedSemiSupervisedClassifier):
    def __init__(
        self,
        kernel: str = "rbf",
        gamma: float = 20.0,
        n_neighbors: int = 7,
        alpha: float = 0.2,
        max_iter: int = 1000,
        tol: float = 0.001,
        n_jobs: int | None = 1,
    ) -> None:
        self.kernel = kernel
        self.gamma = gamma
        self.n_neighbors = n_neighbors
        self.alpha = alpha
        self.max_iter = max_iter
        self.tol = tol
        self.n_jobs = n_jobs

    def _build_semisupervised_estimator(self) -> Any:
        from sklearn.semi_supervised import LabelSpreading

        return LabelSpreading(
            kernel=self.kernel,
            gamma=self.gamma,
            n_neighbors=self.n_neighbors,
            alpha=self.alpha,
            max_iter=self.max_iter,
            tol=self.tol,
            n_jobs=self.n_jobs,
        )


class SelfTrainingLogisticClassifier(EncodedSemiSupervisedClassifier):
    def __init__(
        self,
        threshold: float = 0.75,
        criterion: str = "threshold",
        k_best: int = 10,
        max_iter: int = 10,
        C: float = 1.0,
        estimator_max_iter: int = 2000,
    ) -> None:
        self.threshold = threshold
        self.criterion = criterion
        self.k_best = k_best
        self.max_iter = max_iter
        self.C = C
        self.estimator_max_iter = estimator_max_iter

    def _build_semisupervised_estimator(self) -> Any:
        from sklearn.semi_supervised import SelfTrainingClassifier

        estimator = LogisticRegression(
            C=self.C,
            max_iter=self.estimator_max_iter,
            random_state=42,
            solver="lbfgs",
        )
        return SelfTrainingClassifier(
            estimator=estimator,
            threshold=self.threshold,
            criterion=self.criterion,
            k_best=self.k_best,
            max_iter=self.max_iter,
        )


class LabelPropagationClassificationService(SemiSupervisedClassificationModelService):
    key = "classification.label_propagation"
    display_name = "Label Propagation Classifier"
    problem_kind = ProblemKind.CLASSIFICATION
    guidance = "Uses unlabeled rows to propagate labels across similar examples; useful when only part of the table is labeled."
    recommendation_tier = 85
    params_model = LabelPropagationParams
    param_grid_model = None

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> LabelPropagationClassifier:
        kwargs = dict(estimator_kwargs)
        kwargs.setdefault("n_jobs", 1)
        return LabelPropagationClassifier(**kwargs)


class LabelSpreadingClassificationService(SemiSupervisedClassificationModelService):
    key = "classification.label_spreading"
    display_name = "Label Spreading Classifier"
    problem_kind = ProblemKind.CLASSIFICATION
    guidance = "Smooths labels across similar rows while using unlabeled examples as supporting evidence."
    recommendation_tier = 86
    params_model = LabelSpreadingParams
    param_grid_model = None

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> LabelSpreadingClassifier:
        kwargs = dict(estimator_kwargs)
        kwargs.setdefault("n_jobs", 1)
        return LabelSpreadingClassifier(**kwargs)


class SelfTrainingClassificationService(SemiSupervisedClassificationModelService):
    key = "classification.self_training"
    display_name = "Self-Training Classifier"
    problem_kind = ProblemKind.CLASSIFICATION
    guidance = "Starts from labeled rows, then cautiously adds high-confidence unlabeled rows to improve coverage."
    recommendation_tier = 87
    params_model = SelfTrainingClassificationParams
    param_grid_model = None

    @classmethod
    def _build_estimator(cls, **estimator_kwargs: object) -> SelfTrainingLogisticClassifier:
        return SelfTrainingLogisticClassifier(**estimator_kwargs)
