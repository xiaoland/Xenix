from __future__ import annotations

import pytest
from sqlalchemy import event
from sqlmodel import select

from xenix.exceptions import ValidationError
from xenix.services.artifact_service import ArtifactService, RegisterArtifactInput
from xenix.services.audit_contracts import ArtifactDerivation, AuditReference, CatalogScope, ExecutionOrigin, OutputFilter, ThreadScope
from xenix.services.audit_service import AuditExplanationService, AuditQueryService
from xenix.services.job_service import JobQueryService
from xenix.services.knowledge_task_query import KnowledgeTaskQueryService
from xenix.services.storage.models import (
    ArtifactKind,
    AuditExplanationRow,
    ConversationThreadRow,
    ConversationMessageRow,
    ConversationMessageKind,
    DatasetRow,
    DatasetSourceFormat,
    MLTaskRow,
    MLTaskStatus,
    MLTaskType,
    ProjectRow,
    TrainedModelRow,
)


@pytest.fixture
def recorded_model(storage):
    with storage.session_factory() as session:
        session.add_all(
            [
                ProjectRow(id=101, name="Sales"),
                ConversationThreadRow(id=201, title="Demand"),
                ConversationThreadRow(id=202, title="Other"),
            ]
        )
        session.commit()
        session.add(
            DatasetRow(
                id=102, project_id=101, name="Sales", source_path="sales.csv", source_format=DatasetSourceFormat.CSV
            )
        )
        session.commit()
        session.add_all(
            [
                MLTaskRow(
                    id=103,
                    project_id=101,
                    dataset_id=102,
                    task_type=MLTaskType.FIT,
                    status=MLTaskStatus.SUCCEEDED,
                    origin_thread_id=201,
                    agent_explanation="Use a simple baseline to forecast demand.",
                    submitted_parameters={"test_size": 0.2},
                    request_payload={"seed": 42, "test_size": 0.2},
                ),
                MLTaskRow(
                    id=104,
                    project_id=101,
                    dataset_id=102,
                    task_type=MLTaskType.EVALUATE,
                    status=MLTaskStatus.SUCCEEDED,
                    origin_thread_id=201,
                    result_payload={"evaluation": {"mae": 12}, "split_facts": {"test_rows": 20}},
                ),
                MLTaskRow(
                    id=106,
                    project_id=101,
                    dataset_id=102,
                    task_type=MLTaskType.FIT,
                    status=MLTaskStatus.RUNNING,
                    origin_thread_id=202,
                ),
            ]
        )
        session.commit()
        session.add(
            TrainedModelRow(
                id=105,
                dataset_id=102,
                ml_task_id=103,
                model_key="linear_regression",
                artifact_path="model.pkl",
                metadata_payload={"evaluation_ml_task_id": 104, "best_params": {"alpha": 1}},
            )
        )
        session.commit()
    return AuditReference(kind="model", id=105)


def test_attachable_tables_are_independent_of_the_results_page(storage, app_paths, recorded_model):
    from xenix.services.dataset_service import DatasetService

    datasets = DatasetService(storage.session_factory, app_paths)
    with storage.session_factory() as session:
        session.add_all(
            DatasetRow(
                id=500 + n, project_id=101, name=f"Later {n}", source_path=f"{n}.csv",
                source_format=DatasetSourceFormat.CSV, ml_task_id=103 if n == 0 else None,
            ) for n in range(51)
        )
        session.add(ConversationMessageRow(
            thread_id=201, sequence_index=0, kind=ConversationMessageKind.USER,
            content_payload={"blocks": [{"type": "dataset", "dataset_id": key} for key in [102, *range(501, 551)]]},
        ))
        session.commit()

    assert datasets.list_workspace_datasets(None, thread_id=202) == []
    assert datasets.list_workspace_datasets(None) == []
    for project_id in (None, 101):
        rows = datasets.list_workspace_datasets(project_id, thread_id=201)
        assert len(rows) == len({row.id for row in rows}) == 52
        assert 102 in {row.id for row in rows}


def test_training_wait_and_later_query_share_the_same_evaluation_without_reading_logs(
    storage, recorded_model, app_paths, monkeypatch,
):
    from xenix.services.dataset_service import DatasetService
    from xenix.services.job_scheduler import JobScheduler
    from xenix.services.ml_service import MLService
    from xenix.services.ml_task_service import MLTaskService

    sessions = storage.session_factory
    tasks = MLTaskService(sessions, app_paths)
    scheduler = JobScheduler(sessions, [])
    models = MLService(app_paths, sessions, DatasetService(sessions, app_paths), tasks, scheduler)

    def unexpected_diagnostic(*_args):
        raise AssertionError("Status polling must not load diagnostics")

    monkeypatch.setattr(tasks, "read_task_logs", unexpected_diagnostic)
    monkeypatch.setattr(tasks, "list_ml_task_artifacts", unexpected_diagnostic)
    try:
        settled = models.wait_for_training_models([103], cancel_requested=lambda: False, timeout_seconds=2)
        queried = models.task_group([103, 104])
        assert settled.training_complete
        assert [task.id for task in settled.tasks] == [task.id for task in queried.tasks] == [103, 104]
        assert settled.models[0].id == queried.models_by_task[103].id == recorded_model.id
        assert queried.models_by_task[103].evaluation_task_id == 104
    finally:
        scheduler.shutdown()


def test_wait_distinguishes_timeout_candidate_failure_and_explicit_group_cancel(
    storage, recorded_model, app_paths, monkeypatch,
):
    from xenix.services.dataset_service import DatasetService
    from xenix.services.job_scheduler import JobScheduler
    from xenix.services.ml_service import MLService
    from xenix.services.ml_task_service import MLTaskService

    sessions = storage.session_factory
    scheduler = JobScheduler(sessions, [])
    models = MLService(app_paths, sessions, DatasetService(sessions, app_paths), MLTaskService(sessions, app_paths), scheduler)
    cancelled = []
    monkeypatch.setattr(models, "cancel_task", cancelled.append)
    try:
        with sessions() as session:
            evaluation = session.get(MLTaskRow, 104)
            evaluation.status = MLTaskStatus.FAILED
            session.commit()
        assert models.wait_for_training_models([103, 106], cancel_requested=lambda: False, timeout_seconds=0) is None
        with pytest.raises(ValidationError, match="104.*failed"):
            models.wait_for_training_models([103, 106], cancel_requested=lambda: False, timeout_seconds=1)
        assert not cancelled
        with sessions() as session:
            evaluation = session.get(MLTaskRow, 104)
            evaluation.status = MLTaskStatus.PENDING
            session.commit()
        with pytest.raises(ValidationError, match="cancelled"):
            models.wait_for_training_models([103, 106], cancel_requested=lambda: True, timeout_seconds=1)
        assert cancelled == [106, 104]
        cancelled.clear()
        with pytest.raises(ValidationError, match="cancelled"):
            models.wait_for_task(106, cancel_requested=lambda: True, timeout_seconds=1)
        assert cancelled == [106]
    finally:
        scheduler.shutdown()


def test_current_thread_jobs_read_only_their_own_ml_rows(storage, recorded_model, monkeypatch):
    def reject_global_read(*args, **kwargs):
        pytest.fail("A current-thread job query read the global knowledge library")

    monkeypatch.setattr(KnowledgeTaskQueryService, "list_tasks", reject_global_read)
    loaded = []

    def record_task(task, context):
        loaded.append(task.id)

    event.listen(MLTaskRow, "load", record_task)
    try:
        service = JobQueryService(storage.session_factory)
        assert service.list_jobs(scope=CatalogScope.EMPTY) == []
        jobs = service.list_jobs(scope=ThreadScope(201))
        assert set(loaded) == {103, 104}
        assert {(job.raw_reference, job.thread_title, job.target) for job in jobs} == {
            (103, "Demand", "Sales"), (104, "Demand", "Sales"),
        }
        assert service.list_jobs(domain="knowledge", scope=ThreadScope(201)) == []
    finally:
        event.remove(MLTaskRow, "load", record_task)


def test_scopes_evidence_and_versioned_interpretation(storage, recorded_model):
    query = AuditQueryService(storage.session_factory)
    assert query.list_outputs(CatalogScope.EMPTY) == []
    assert recorded_model in [item.reference for item in query.list_outputs(CatalogScope.ALL)]
    assert [s.reference for s in query.list_outputs(ThreadScope(201))] == [recorded_model]
    assert query.list_outputs(ThreadScope(202)) == []
    jobs = JobQueryService(storage.session_factory)
    assert {j.raw_reference for j in jobs.list_jobs(scope=ThreadScope(201))} == {103, 104}
    assert jobs.list_jobs(scope=CatalogScope.EMPTY) == []
    detail = query.get_detail(recorded_model)
    assert detail.submitted_parameters == {"test_size": 0.2}
    assert detail.effective_parameters == {"seed": 42, "test_size": 0.2}
    assert detail.selected_parameters == {"alpha": 1}
    assert detail.evidence["evaluation"]["evaluation"]["mae"] == 12
    assert detail.explanations == []
    writer = AuditExplanationService(storage.session_factory)
    for text in [
        "Average error is 12 units on held-out data.",
        "Correction: this test does not establish seasonal accuracy.",
    ]:
        writer.explain(
            recorded_model,
            text=text,
            evidence=[AuditReference(kind="task", id=104)],
            thread_id=201,
            tool_call_message_id=None,
        )
    detail = query.get_detail(recorded_model)
    assert len(detail.explanations) == 2
    assert detail.explanations[0].text.startswith("Correction:")
    assert detail.evidence["evaluation"]["evaluation"]["mae"] == 12
    with pytest.raises(ValidationError, match="associated"):
        writer.explain(
            recorded_model, text="Unrelated", evidence=[recorded_model], thread_id=202, tool_call_message_id=None
        )
    with pytest.raises(ValidationError, match="Wait"):
        writer.explain(
            AuditReference(kind="task", id=106),
            text="Premature conclusion",
            evidence=[AuditReference(kind="task", id=106)],
            thread_id=202,
            tool_call_message_id=None,
        )


def test_artifact_origin_survives_missing_tool_result_and_deleted_conversation(storage, tmp_path):
    with storage.session_factory() as session:
        session.add(ConversationThreadRow(id=201, title="Graph"))
        session.commit()
    path = tmp_path / "chart.svg"
    path.write_text("<svg/>")
    artifact = ArtifactService(storage.session_factory).register_artifact(
        RegisterArtifactInput(
            kind=ArtifactKind.IMAGE,
            title="Demand",
            absolute_path=str(path),
            mime_type="image/svg+xml",
            derivation=ArtifactDerivation(
                operation="analysis.graph",
                origin=ExecutionOrigin(thread_id=201, explanation="Show demand by region."),
                effective_parameters={"mark": "bar"},
            ),
        )
    )
    ref = AuditReference(kind="artifact", id=artifact.id)
    query = AuditQueryService(storage.session_factory)
    assert [item.reference for item in query.list_outputs(ThreadScope(201))] == [ref]
    AuditExplanationService(storage.session_factory).explain(
        ref,
        text="Compare regions; this is descriptive, not causal.",
        evidence=[ref],
        thread_id=201,
        tool_call_message_id=None,
    )
    with storage.session_factory() as session:
        session.delete(session.get(ConversationThreadRow, 201))
        session.commit()
        assert len(list(session.exec(select(AuditExplanationRow)))) == 1
    path.unlink()
    detail = query.get_detail(ref)
    assert not detail.summary.thread_available
    assert detail.summary.thread_id == 201
    assert detail.explanations[0].text.startswith("Compare")
    assert not detail.files[0].available
    assert detail.effective_parameters == {"mark": "bar"}


def test_reused_model_explanation_is_attributed_to_new_conversation(storage, recorded_model):
    with storage.session_factory() as session:
        for thread_id in (201, 202):
            session.add(ConversationMessageRow(
                thread_id=thread_id,
                sequence_index=0,
                kind=ConversationMessageKind.TOOL_CALL,
                tool_id="audit.inspect",
                arguments_payload={"reference": recorded_model.model_dump()},
            ))
        session.commit()
    query = AuditQueryService(storage.session_factory)
    original = query.list_outputs(ThreadScope(201))
    assert [(item.reference, item.membership) for item in original] == [(recorded_model, "generated")]
    assert query.list_outputs(ThreadScope(201), filters=OutputFilter(membership="referenced")) == []
    items = query.list_outputs(ThreadScope(202))
    assert items[0].membership == "referenced"
    assert items[0].thread_id == 201
    selected = OutputFilter(membership="referenced", task_id=103, category="model", search="  MoDeL: ")
    assert query.list_outputs(ThreadScope(202), filters=selected, limit=1) == items[:1]
    assert not query.list_outputs(ThreadScope(202), filters=selected, offset=1)
    assert not query.list_outputs(ThreadScope(201), filters=selected)
    assert not query.list_outputs(ThreadScope(202), filters=OutputFilter(membership="generated"), limit=1)
    assert [item.reference for item in query.list_outputs(
        ThreadScope(202), filters=OutputFilter(membership="referenced"), limit=1,
    )] == [recorded_model]
    AuditExplanationService(storage.session_factory).explain(
        recorded_model,
        text="For this purchasing plan, allow a buffer of 12 units; seasonality is untested.",
        evidence=[AuditReference(kind="task", id=104)],
        thread_id=202,
        tool_call_message_id=None,
    )
    detail = query.get_detail(recorded_model, thread_id=202)
    assert detail.explanations[0].thread_id == 202
    assert detail.summary.thread_id == 201
    assert {
        job.raw_reference for job in JobQueryService(storage.session_factory).list_jobs(scope=ThreadScope(202))
    } == {106}


def test_public_audit_tools_save_interpretation_with_validated_evidence(storage, recorded_model):
    from xenix.services.agent.audit_tools import register_audit_tools
    from xenix.services.llm.tool_registry import AgentToolRegistry
    from xenix.services.llm.tool_protocol import ToolExecutionContext

    registry = AgentToolRegistry()
    register_audit_tools(registry, storage.session_factory)
    context = ToolExecutionContext(thread_id=201, tool_call_message_id=None)
    result = registry.invoke(
        tool_name="audit.inspect", arguments={"reference": recorded_model.model_dump()}, context=context
    )
    assert result.value["evidence"]["evaluation"]["evaluation"]["mae"] == 12
    saved = registry.invoke(
        tool_name="audit.explain",
        arguments={
            "reference": recorded_model.model_dump(),
            "explanation": "Average held-out error is 12 units. Check whether this buffer is affordable before purchasing.",
            "evidence": [{"kind": "task", "id": 104}],
        },
        context=context,
    )
    assert saved.value["saved"] is True
    with pytest.raises(ValidationError):
        registry.invoke(
            tool_name="audit.explain",
            arguments={
                "reference": recorded_model.model_dump(),
                "explanation": "   ",
                "evidence": [{"kind": "task", "id": 104}],
            },
            context=context,
        )
