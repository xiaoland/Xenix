"""Translate registry tree parameters into sklearn estimator options."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel


def tree_estimator_parameters(
    parameters: Mapping[str, object], *, unlimited_depth: bool = False,
) -> dict[str, object]:
    options = dict(parameters)
    if unlimited_depth and options.get("max_depth") == 0:
        options["max_depth"] = None
    if options.get("max_features") == "all":
        options["max_features"] = 1.0
    options.setdefault("random_state", 42)
    return options


def adaboost_parameter_grid(param_grid: BaseModel) -> dict[str, list[Any]]:
    return {
        ("model__estimator__max_depth" if name == "estimator_max_depth" else f"model__{name}"): list(values)
        for name, values in param_grid.model_dump(mode="json", by_alias=True).items()
    }
