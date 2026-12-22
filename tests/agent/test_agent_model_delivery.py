from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from xenix.exceptions import ValidationError
from xenix.services.agent.tools import ToolServices, build_agent_tools
from xenix.services.llm import AgentToolRegistry
from xenix.services.llm.tool_protocol import ToolExecutionContext, ToolSuccess
from xenix.services.ml_service import MLTaskGroup
from xenix.services.storage.models import MLTaskArtifactKind


def _model_registry(app_paths, tmp_path: Path, ml_service) -> AgentToolRegistry:
    registry = AgentToolRegistry(paged_results_dir=tmp_path / "pages")
    for tool in build_agent_tools(
        ToolServices(
            paths=app_paths,
            dataset_service=SimpleNamespace(),  # type: ignore[arg-type]
            data_cleaning_service=SimpleNamespace(),  # type: ignore[arg-type]
            data_transform_service=SimpleNamespace(),  # type: ignore[arg-type]
            ml_service=ml_service,
            artifact_service=SimpleNamespace(),  # type: ignore[arg-type]
        ),
    ):
        if tool.name.startswith("model."):
            registry.register(tool)
    return registry


def test_entire_tuning_grid_is_checked_before_scheduling(app_paths, tmp_path) -> None:
    registry = _model_registry(app_paths, tmp_path, SimpleNamespace())
    with pytest.raises(ValidationError) as caught:
        registry.invoke(
            tool_name="model.hyper_train",
            arguments={
                "binding_id": 110,
                "param_grids_by_model": {"ridge": {"alpha": [1.0]}, "lasso": {"alpha": 0.1}},
                "explanations_by_model": {"ridge": "First reason.", "lasso": "Second reason."},
            },
            context=ToolExecutionContext(thread_id=107, tool_call_message_id=108),
        )
    assert caught.value.error_code == "llm_tool_arguments_invalid"
    assert caught.value.error_details["validation_errors"][0]["field"] == "param_grids_by_model.lasso.alpha"


@pytest.mark.parametrize(
    ("tool_name", "arguments", "error"),
    [
        (
            "model.train",
            {"models": ["ridge", "lasso"]},
            "must explain every selected model exactly once",
        ),
        (
            "model.hyper_train",
            {
                "param_grids_by_model": {"ridge": {"alpha": [1.0]}},
                "explanations_by_model": {"ridge": "First reason.", "regression.ridge": "Second reason."},
            },
            "aliases must not duplicate a model",
        ),
        (
            "model.train",
            {"models": ["ridge"], "params_by_model": {"ridge": {}, "regression.ridge": {}}},
            "params_by_model assigns multiple entries to regression.ridge",
        ),
        (
            "model.train",
            {"models": ["ridge"], "params_by_model": {"regression.lasso": {}}},
            "params_by_model includes unselected models: regression.lasso",
        ),
        (
            "model.hyper_train",
            {"param_grids_by_model": {"ridge": {"alpha": [1.0]}, "regression.ridge": {"alpha": [2.0]}}},
            "param_grids_by_model assigns multiple entries to regression.ridge",
        ),
    ],
)
def test_model_parameter_keys_rejected_before_scheduling(app_paths, tmp_path, tool_name, arguments, error) -> None:
    registry = _model_registry(app_paths, tmp_path, SimpleNamespace())
    with pytest.raises(ValidationError) as caught:
        registry.invoke(
            tool_name=tool_name,
            arguments={"binding_id": 110, "explanations_by_model": {"ridge": "Regularize the fit."}, **arguments},
            context=ToolExecutionContext(thread_id=107, tool_call_message_id=108),
        )
    assert error in str(caught.value)


@pytest.mark.parametrize("tune", [False, True])
def test_completed_training_exposes_evaluation_report_without_an_extra_query(
    app_paths,
    tmp_path: Path,
    tune: bool,
) -> None:
    fit = SimpleNamespace(id=104, result_payload={"trained_model_id": 102})
    evaluation = SimpleNamespace(id=105, result_payload={"metric": 0.9})
    report = SimpleNamespace(artifact_id=106, artifact_kind=MLTaskArtifactKind.EVALUATION_REPORT)
    ml = SimpleNamespace(
        get_column_binding=lambda _id: SimpleNamespace(dataset_id=111),
        fit_with_evaluate=lambda _input: fit,
        tune_with_evaluate=lambda _input: fit,
        wait_for_training_models=lambda *_args, **_kwargs: MLTaskGroup(
            [fit], [evaluation],
            {104: SimpleNamespace(id=102, ml_task_id=104, model_key="regression.ridge", evaluation_task_id=105)},
        ),
        task_artifacts=lambda task_id: [report] if task_id == 105 else [],
    )
    registry = _model_registry(app_paths, tmp_path, ml)
    context = ToolExecutionContext(thread_id=107, tool_call_message_id=108)
    if tune:
        outcome = registry.invoke(
            tool_name="model.hyper_train",
            arguments={
                "binding_id": 110,
                "explanations_by_model": {"regression.ridge": "Use regularization to reduce overfitting."},
                "param_grids_by_model": {"regression.ridge": {"alpha": [1.0]}},
            },
            context=context,
        )
    else:
        outcome = registry.invoke(
            tool_name="model.train",
            arguments={
                "binding_id": 110,
                "explanations_by_model": {"regression.ridge": "Use regularization to reduce overfitting."},
                "models": ["regression.ridge"],
            },
            context=context,
        )
    assert isinstance(outcome, ToolSuccess)
    assert any(
        item["uri"] == "artifact://106" and item["ml_task_id"] == 105
        for item in outcome.value["artifacts"]
    )


def test_apply_delivers_finalized_dataset_and_facts_without_task_query(
    app_paths,
    tmp_path: Path,
) -> None:
    payload = {
        "task_id": 101,
        "trained_model_id": 102,
        "model_key": "forecasting.holt_winters",
        "output_file_path": "worker-output.csv",
        "canonical_output_path": "derived.parquet",
        "result_dataset_id": 103,
        "row_count": 12,
        "summary": {
            "row_count": 12,
            "input_file_count": 0,
            "apply_mode": "future_horizon",
            "horizon": 6,
            "group_count": 2,
        },
    }
    task = SimpleNamespace(id=101, result_payload=payload)
    artifact = SimpleNamespace(artifact_id=109, artifact_kind=MLTaskArtifactKind.APPLY_RESULT)
    ml = SimpleNamespace(
        apply=lambda _input: task,
        wait_for_task=lambda *_args, **_kwargs: task,
        task_artifacts=lambda _id: [artifact],
    )
    registry = _model_registry(app_paths, tmp_path, ml)
    outcome = registry.invoke(
        tool_name="model.apply",
        arguments={
            "trained_model_id": 102,
            "horizon": 6,
            "explanation": "Forecast six periods for replenishment planning.",
        },
        context=ToolExecutionContext(thread_id=107, tool_call_message_id=108),
    )
    assert isinstance(outcome, ToolSuccess)
    result = outcome.value
    assert result["result_dataset_id"] == 103
    assert result["result"]["result_dataset_id"] == result["result_dataset_id"]
    assert result["uri"] == "artifact://109"
    assert result["result"]["row_count"] == 12
    assert result["result"]["summary"] == payload["summary"]
    assert "output_file_path" not in result["result"]


def test_family_metadata_can_deliver_candidate_training_contracts_together(
    app_paths,
    tmp_path: Path,
) -> None:
    registry = _model_registry(app_paths, tmp_path, SimpleNamespace())
    context = ToolExecutionContext(thread_id=107, tool_call_message_id=108)
    family_outcome = registry.invoke(
        tool_name="model.metadata",
        arguments={"model_family": "forecasting", "include_details": True},
        context=context,
    )
    assert isinstance(family_outcome, ToolSuccess)
    models = family_outcome.value["models"]
    assert len(models) >= 2
    for model in models:
        direct_outcome = registry.invoke(
            tool_name="model.metadata",
            arguments={"model_key": model["model_key"]},
            context=context,
        )
        assert isinstance(direct_outcome, ToolSuccess)
        assert model == direct_outcome.value["models"][0]
        assert model["param_schema"]
