"""Resolve provider-facing names and options before model tools perform any writes."""

from ...exceptions import ValidationError
from ..llm.tool_protocol import ToolExecutionContext
from ..ml.registry import get_model_catalog_entry, list_model_catalog
from ..ml.types import ModelCatalogEntry
from ..ml_service import FitWithEvaluateInput, TuneWithEvaluateInput
from ._model_keys import normalize_model_keys, normalize_model_mapping
from ._tool_common import execution_origin
from .tool_inputs import ModelHyperTrainInput, ModelMetadataInput, ModelTrainInput
from .tool_results import CatalogModel, CatalogResult


def query_catalog(query: ModelMetadataInput, aliases: dict[str, str]) -> CatalogResult:
    if query.model_key is not None:
        (key,) = normalize_model_keys([query.model_key], aliases, field_name="model_key")
        entries = [get_model_catalog_entry(key)]
    else:
        entries = list_model_catalog()
    if query.model_family is not None:
        entries = [entry for entry in entries if entry.model_family.value == query.model_family]
    entries = sorted(entries, key=lambda entry: (
        entry.model_family.value,
        entry.model_task_kind.value,
        entry.evaluation_kind.value,
        entry.problem_kind.value if entry.problem_kind is not None else "",
        entry.recommendation_tier,
        entry.model_key,
    ))
    details = query.model_key is not None or query.include_details or query.include_param_grid_schema
    models = [
        _catalog_model(entry, include_details=details, include_param_grid_schema=query.include_param_grid_schema)
        for entry in entries
    ]
    return CatalogResult(model_keys=[model["model_key"] for model in models], models=models)


def _catalog_model(
    entry: ModelCatalogEntry,
    *,
    include_details: bool,
    include_param_grid_schema: bool,
) -> CatalogModel:
    payload: CatalogModel = {
        "model_key": entry.model_key,
        "display_name": entry.display_name,
        "description": entry.guidance,
        "problem_kind": entry.problem_kind.value if entry.problem_kind is not None else None,
        "evaluation_kind": entry.evaluation_kind.value,
        "model_family": entry.model_family.value,
        "model_task_kind": entry.model_task_kind.value,
        "family": entry.family,
        "recommendation_tier": entry.recommendation_tier,
        "supports_fit": entry.supports_fit,
        "supports_evaluation": entry.supports_evaluation,
        "supports_apply": entry.supports_apply,
        "apply_mode": entry.apply_mode.value,
        "supports_hyperparameter_tuning": entry.supports_hyperparameter_tuning,
    }
    if include_details:
        payload.update(
            {
                "summary_metric_name": entry.summary_metric_name,
                "requires_target": entry.requires_target,
                "train_role_schema": entry.train_role_schema.model_dump(mode="json"),
                "apply_role_schema": entry.apply_role_schema.model_dump(mode="json"),
                "result_contract": entry.result_contract.model_dump(mode="json"),
            }
        )
        payload["param_schema"] = entry.param_schema
    if include_param_grid_schema:
        payload["param_grid_schema"] = entry.param_grid_schema
    return payload


def training_requests(
    inputs: ModelTrainInput | ModelHyperTrainInput, aliases: dict[str, str], context: ToolExecutionContext,
) -> list[FitWithEvaluateInput | TuneWithEvaluateInput]:
    """Resolve the entire batch, including explanation coverage, before scheduling its first task."""
    if isinstance(inputs, ModelTrainInput):
        keys = normalize_model_keys(inputs.models, aliases, field_name="models")
        params = normalize_model_mapping(inputs.params_by_model or {}, aliases, field_name="params_by_model")
        unselected = params.keys() - keys
        if unselected:
            raise ValidationError(f"params_by_model includes unselected models: {', '.join(sorted(unselected))}.")
        settings = {key: params.get(key, {}) for key in keys}
    else:
        settings = normalize_model_mapping(inputs.param_grids_by_model, aliases, field_name="param_grids_by_model")

    explanations = normalize_model_mapping(inputs.explanations_by_model, aliases, field_name="explanations_by_model")
    if explanations.keys() != settings.keys():
        raise ValidationError("explanations_by_model must explain every selected model exactly once.")

    requests: list[FitWithEvaluateInput | TuneWithEvaluateInput] = []
    for key, options in settings.items():
        origin = execution_origin(context, inputs, explanations[key])
        if isinstance(inputs, ModelTrainInput):
            requests.append(FitWithEvaluateInput(
                origin=origin, binding_id=inputs.binding_id, run_name=inputs.run_name, model_key=key, params=options,
            ))
        else:
            requests.append(TuneWithEvaluateInput(
                origin=origin, binding_id=inputs.binding_id, run_name=inputs.run_name, model_key=key, param_grid=options,
            ))
    return requests
