from pathlib import Path

import pytest

from xenix.exceptions import ValidationError
from xenix.services.analysis_graph import AnalysisGraphService, GraphDatasetInput
from xenix.services.audit_contracts import AuditReference, ThreadScope
from xenix.services.audit_service import AuditQueryService
from xenix.services.dataset_contracts import (
    DatasetDerivationInput, DatasetDerivationSourceInput, PublishDatasetInput, RegisterDatasetInput,
)
from xenix.services.dataset_export_service import DatasetExportService
from xenix.services.dataset_publication import integrate_datasets
from xenix.services.dataset_service import DatasetService
from xenix.services.preprocessing_worker import InlinePreprocessingWorkerRunner, LocalPreprocessingWorkerRunner


def test_spawned_dataset_registration_preserves_origin_inputs_and_effects(storage, app_paths, tmp_path):
    source = tmp_path / "sales.csv"
    source.write_text("region,sales\nnorth,12\nsouth,15\n")
    datasets = DatasetService(storage.session_factory, app_paths)
    imported = datasets.register_dataset(RegisterDatasetInput(source_path=str(source), name="Sales"))
    result = LocalPreprocessingWorkerRunner().publish(
        PublishDatasetInput.model_validate({
            "output_path": str(source),
            "name": "Prepared sales",
            "summary": "Registered",
            "derivation": {
                "operation_name": "data.clean",
                "origin_thread_id": 201,
                "tool_call_message_id": 202,
                "agent_explanation": "Remove duplicate orders before descriptive analysis.",
                "parameters_payload": {"operations": [{"operation": "duplicate.exact_rows"}]},
                "inputs": [{"dataset_id": imported.id, "alias": "sales"}],
            },
            "metadata_payload": {"cleaning_report": {"row_count_before": 2, "row_count_after": 2}},
        }),
        paths=app_paths,
    )
    query = AuditQueryService(storage.session_factory)
    ref = AuditReference(kind="dataset", id=result.dataset_id)
    assert [item.reference for item in query.list_outputs(ThreadScope(201))] == [ref]
    detail = query.get_detail(ref)
    assert detail.inputs[0].reference.id == imported.id
    assert detail.inputs[0].role == "sales"
    assert detail.evidence["cleaning_report"]["row_count_after"] == 2
    assert detail.summary.rationale.startswith("Remove duplicate")
    assert detail.files[0].available


def test_rendered_chart_records_configuration_without_injected_rows(app_paths, tmp_path):
    source = tmp_path / "sales.csv"
    source.write_text("region,sales\nnorth,12\nsouth,15\n")
    result = AnalysisGraphService(app_paths).graph_dataset(
        GraphDatasetInput(
            source_path=str(source),
            dataset_name="Sales",
            spec={
                "mark": "bar",
                "encoding": {
                    "x": {"field": "region", "type": "nominal"},
                    "y": {"field": "sales", "type": "quantitative"},
                },
                "usermeta": {"data": "Keep this literal business label"},
            },
        )
    )
    assert Path(result.output_path).is_file()
    assert result.effective_parameters["mark"] == "bar"
    assert result.effective_parameters["usermeta"]["data"] == "Keep this literal business label"
    assert result.effective_parameters["data"] == {"name": "data"}
    assert "datasets" not in result.effective_parameters


@pytest.mark.parametrize(
    ("spec", "diagnostic"),
    [
        ({"layer": [{"mark": "bar"}, {"data": {"values": []}}]}, "spec.layer[1].data"),
        ({"hconcat": [{"facet": "x", "spec": {"datasets": {"extra": []}}}]}, "spec.hconcat[0].spec.datasets"),
        (
            {"mark": "point", "transform": [{"filter": "true"}, {"lookup": "x", "from": {"data": {"name": "y"}}}]},
            "spec.transform[1].from.data",
        ),
        ({"mark": "line", "usermeta": {"url": "https://example.com"}}, "spec.usermeta.url"),
        ({"vconcat": [{"transform": [{"type": "wordcloud"}]}]}, "wordcloud_spec"),
    ],
)
def test_chart_rejects_nested_sources_and_unsupported_transforms(app_paths, tmp_path, spec, diagnostic):
    source = tmp_path / "data.csv"
    source.write_text("x,y\n1,2\n")
    with pytest.raises(ValidationError) as exc:
        AnalysisGraphService(app_paths).graph_dataset(
            GraphDatasetInput(source_path=str(source), dataset_name="Sales", spec=spec)
        )
    assert diagnostic in str(exc.value)


def test_wordcloud_records_actual_options(app_paths, tmp_path):
    source = tmp_path / "terms.csv"
    source.write_text("word,count\ndemand,12\nstock,15\n")
    result = AnalysisGraphService(app_paths).graph_dataset(GraphDatasetInput(
        source_path=str(source), dataset_name="Topics", wordcloud_spec={"word_field": "word", "count_field": "count"},
    ))
    assert Path(result.output_path).is_file()
    assert result.effective_parameters["random_state"] == 42
    assert result.effective_parameters["width"] > 0
    assert result.effective_parameters["font_size_range"][0] < result.effective_parameters["font_size_range"][1]
    assert result.effective_parameters["colors"].keys() == {"demand", "stock"}


def test_scripted_harness_creates_interprets_and_reopens_actual_chart(storage, app_paths, tmp_path):
    from types import SimpleNamespace

    from xenix.services.agent import AgentHarnessService, SubmitUserTurnInput
    from xenix.services.agent.audit_tools import register_audit_tools
    from xenix.services.agent.tool_catalog import AgentToolCatalog
    from xenix.services.agent.tools import ToolServices, build_agent_tools
    from xenix.services.artifact_service import ArtifactService
    from xenix.services.llm import AgentToolRegistry, LLMConversationService, ProviderResponse, ProviderToolCall

    source = tmp_path / "sales.csv"
    source.write_text("region,sales\nnorth,12\nsouth,15\n")
    datasets = DatasetService(storage.session_factory, app_paths)
    dataset = datasets.register_dataset(RegisterDatasetInput(source_path=str(source), name="Sales"))
    registry = AgentToolRegistry(paged_results_dir=tmp_path / "pages")
    for tool in build_agent_tools(
        ToolServices(
            paths=app_paths,
            dataset_service=datasets,
            data_cleaning_service=SimpleNamespace(),  # type: ignore[arg-type]
            data_transform_service=SimpleNamespace(),  # type: ignore[arg-type]
            ml_service=SimpleNamespace(),  # type: ignore[arg-type]
            artifact_service=ArtifactService(storage.session_factory),
        ),
        analysis_graph_service=AnalysisGraphService(app_paths),
    ):
        if tool.name == "analysis.graph":
            registry.register(tool)
    register_audit_tools(registry, storage.session_factory)
    catalog = AgentToolCatalog(registry.list_specs())
    registry.register(catalog.activation_tool())

    class Provider:
        calls = 0
        artifact_id = None

        def complete(self, messages, definitions):
            self.calls += 1
            if self.calls == 1:
                name, arguments = "agent.tools.activate", {"names": ["analysis.graph", "audit"]}
            elif self.calls in {2, 3}:
                assert "audit.explain" in {item.name for item in definitions}
                name = "analysis.graph"
                arguments = {"dataset_id": dataset.id, "spec": {"mark": "bar", "encoding": {"x": {"field": "region", "type": "nominal"}, "y": {"field": "sales", "type": "quantitative"}}}}
                if self.calls == 3:
                    assert messages[-1].tool_result_value["type"] == "tool_failure"
                    arguments["explanation"] = "Compare regional sales before allocating inventory."
            elif self.calls == 4:
                self.artifact_id = messages[-1].tool_result_value["artifact_id"]
                name, arguments = "audit.inspect", {"reference": {"kind": "artifact", "id": self.artifact_id}}
            elif self.calls == 5:
                assert messages[-1].tool_result_value["effective_parameters"]["mark"] == "bar"
                name, arguments = "audit.explain", {"reference": {"kind": "artifact", "id": self.artifact_id}, "explanation": "South has 15 sales versus 12 in North. This describes these records; it does not predict future demand.", "evidence": [{"kind": "artifact", "id": self.artifact_id}]}
            else:
                assert messages[-1].tool_result_value["saved"]
                return ProviderResponse(assistant_content_blocks=[{"type": "text", "text": f"Review the regional comparison: [chart](artifact://{self.artifact_id})."}])
            return ProviderResponse(tool_calls=[ProviderToolCall(provider_call_id=f"call-{self.calls}", tool_name=name, provider_name=name.replace(".", "_"), arguments=arguments)])

    provider = Provider()
    conversation = LLMConversationService(session_factory=storage.session_factory, tool_registry=registry)
    harness = AgentHarnessService(conversation_service=conversation, provider=provider, tool_name_scope_provider=catalog.scope_names)
    snapshot = harness.submit_user_turn(SubmitUserTurnInput(text="Compare regions and explain what the chart means."))
    reopened = conversation.get_thread_snapshot(snapshot.thread.id)
    assert reopened.messages[-1].kind.value == "assistant"
    detail = AuditQueryService(storage.session_factory).get_detail(AuditReference(kind="artifact", id=provider.artifact_id))
    assert detail.summary.thread_id == reopened.thread.id
    assert detail.summary.rationale.startswith("Compare regional")
    assert detail.explanations[0].text.startswith("South has 15")
    assert detail.files[0].available


def test_integrations_are_independent_and_failed_export_disposes_only_its_own_table(
    storage, app_paths, tmp_path, monkeypatch,
):
    source = tmp_path / "regions.csv"
    source.write_text("region,sales\nnorth,12\n")
    datasets = DatasetService(storage.session_factory, app_paths)
    original = datasets.register_dataset(RegisterDatasetInput(source_path=str(source), name="Sales"))
    derivation = DatasetDerivationInput(
        operation_name="data.integrate", inputs=[DatasetDerivationSourceInput(dataset_id=original.id)],
    )
    first = integrate_datasets(app_paths, datasets, derivation)
    second = integrate_datasets(app_paths, datasets, derivation)
    assert first != second and first.read_bytes() == second.read_bytes()
    worker = InlinePreprocessingWorkerRunner()
    request = PublishDatasetInput(output_path=first, name="Merged", summary="Integrated", derivation=derivation)
    published = worker.publish(request, app_paths)
    assert published.artifact_id and published.inspection["row_count"] == 1

    def reject_export(*args, **kwargs):
        raise OSError("export failed")

    monkeypatch.setattr(DatasetExportService, "materialize_dataset_export_artifact", reject_export)
    with pytest.raises(OSError, match="export failed"):
        worker.publish(request.model_copy(update={"output_path": second}), app_paths)
    assert {row.id for row in datasets.list_datasets()} == {original.id, published.dataset_id}


def test_graph_and_tool_share_mode_and_wordcloud_validation() -> None:
    import pytest
    from pydantic import ValidationError

    from xenix.services.analysis_graph.contracts import GraphSpec

    for invalid in (
        {}, {"spec": {"mark": "line"}, "wordcloud_spec": {}},
        {"wordcloud_spec": {"top_n": 81}}, {"wordcloud_spec": {"width": True}},
        {"wordcloud_spec": {"word_field": "   "}}, {"wordcloud_spec": {"other": 1}},
    ):
        with pytest.raises(ValidationError):
            GraphSpec.model_validate(invalid)
        with pytest.raises(ValidationError):
            GraphDatasetInput(source_path="terms.csv", dataset_name="terms", **invalid)
    spec = GraphSpec.model_validate({"wordcloud_spec": {"word_field": " term "}})
    bound = spec.for_dataset(source_path="terms.csv", dataset_name="terms")
    assert bound.wordcloud_spec is spec.wordcloud_spec
    assert bound.wordcloud_spec.word_field == "term"
