from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

from ...exceptions import ValidationError
from ..ml.registry import get_model_catalog_entry, list_model_catalog, list_model_keys
from ..ml.types import EvaluationKind, ModelCatalogEntry, ModelTaskKind


type _MappingField = Literal["params_by_model", "param_grids_by_model", "explanations_by_model"]

_MODEL_ALIAS_SUFFIXES = {
    "classification",
    "classifier",
    "clustering",
    "regression",
    "regressor",
}
_MODEL_KEY_ALIAS_OVERRIDES = {
    "k_neighbors": "regression.knn",
    "kneighbors": "regression.knn",
    "k_neighbors_classifier": "classification.knn",
    "kneighborsclassifier": "classification.knn",
    "k_neighbors_regressor": "regression.knn",
    "kneighborsregressor": "regression.knn",
}


def normalize_model_mapping[Value](
    values: dict[str, Value], aliases: dict[str, str], *, field_name: _MappingField,
) -> dict[str, Value]:
    """Reject two aliases assigning different settings or rationales to the same model."""
    keys = normalize_model_keys(values, aliases, field_name=field_name)
    normalized: dict[str, Value] = {}
    for key, value in zip(keys, values.values(), strict=True):
        if key in normalized:
            if field_name == "explanations_by_model":
                raise ValidationError("Explain each selected model once; aliases must not duplicate a model.")
            raise ValidationError(f"{field_name} assigns multiple entries to {key}. Use one key per model.")
        normalized[key] = value
    return normalized


def normalize_model_keys(
    raw_keys: Iterable[str], aliases: dict[str, str], *, field_name: _MappingField | Literal["models", "model_key"],
) -> list[str]:
    """Preserve order and duplicates so callers can apply their own collision rules."""
    normalized: list[str] = []
    failures: list[str] = []
    for raw_key in raw_keys:
        model_key = canonical_model_key(raw_key, aliases)
        if model_key is None:
            failures.append(raw_key)
        elif field_name == "param_grids_by_model" and not get_model_catalog_entry(model_key).supports_hyperparameter_tuning:
            failures.append(f"{raw_key} lacks hyperparameter_tuning support")
        else:
            normalized.append(model_key)
    if failures:
        raise ValidationError(model_key_error_message(field_name, failures))
    return normalized


def canonical_model_key(raw_key: str, aliases: dict[str, str]) -> str | None:
    value = raw_key.strip()
    available = set(list_model_keys())
    if value in available:
        return value
    lowered = value.lower()
    if lowered in available:
        return lowered
    for token in model_key_alias_tokens(value):
        aliased = aliases.get(token)
        if aliased in available:
            return aliased
    return None


def build_model_key_aliases() -> dict[str, str]:
    aliases: dict[str, str] = {}
    priorities: dict[str, int] = {}
    for entry in list_model_catalog():
        priority = model_alias_priority(entry)
        for token in model_entry_alias_tokens(entry):
            if priority < priorities.get(token, 100):
                aliases[token] = entry.model_key
                priorities[token] = priority
    aliases.update(_MODEL_KEY_ALIAS_OVERRIDES)
    return aliases


def model_entry_alias_tokens(entry: ModelCatalogEntry) -> set[str]:
    leaf_key = entry.model_key.split(".", 1)[-1]
    values = {
        entry.model_key,
        entry.model_key.replace(".", "_"),
        leaf_key,
        entry.display_name,
        f"{entry.evaluation_kind.value}_{leaf_key}",
        f"{entry.model_family.value}_{leaf_key}",
        f"{entry.model_task_kind.value}_{leaf_key}",
    }
    if entry.problem_kind is not None:
        values.add(f"{entry.problem_kind.value}_{leaf_key}")
    tokens: set[str] = set()
    for value in values:
        for token in model_key_alias_tokens(value):
            tokens.add(token)
            stripped = strip_model_alias_suffix(token)
            if stripped:
                tokens.update(model_key_alias_tokens(stripped))
    return tokens


def model_alias_priority(entry: ModelCatalogEntry) -> int:
    if entry.evaluation_kind is EvaluationKind.REGRESSION:
        return 0
    if entry.evaluation_kind is EvaluationKind.CLASSIFICATION:
        return 1
    task_order = {
        ModelTaskKind.SEGMENTER: 2,
        ModelTaskKind.TEXT_ANALYZER: 3,
        ModelTaskKind.RETRIEVER: 4,
        ModelTaskKind.ANOMALY_SCORER: 5,
        ModelTaskKind.RULE_MINER: 6,
        ModelTaskKind.RECOMMENDER: 7,
    }
    return task_order.get(entry.model_task_kind, 100)


def model_key_alias_tokens(value: str) -> list[str]:
    token = "".join(char.lower() if char.isalnum() else "_" for char in value).strip("_")
    while "__" in token:
        token = token.replace("__", "_")
    if not token:
        return []
    compact = token.replace("_", "")
    return [token] if compact == token else [token, compact]


def strip_model_alias_suffix(token: str) -> str:
    parts = token.split("_")
    if len(parts) > 1 and parts[-1] in _MODEL_ALIAS_SUFFIXES:
        return "_".join(parts[:-1])
    return ""


def model_key_error_message(field_name: str, failures: list[str]) -> str:
    return (
        f"{field_name} contains unsupported model keys: {', '.join(failures)}. "
        "Call model.metadata to inspect available canonical model keys. "
        f"Available keys: {', '.join(list_model_keys())}."
    )


__all__ = ["build_model_key_aliases", "normalize_model_keys", "normalize_model_mapping"]
