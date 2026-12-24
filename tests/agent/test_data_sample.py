from pathlib import Path

import pandas as pd

from xenix.services.agent._data_derivation import dataset_derivation
from xenix.services.agent.tool_inputs import DataSampleInput
from xenix.services.audit_contracts import AuditReference, ThreadScope
from xenix.services.audit_service import AuditQueryService
from xenix.services.data_transform import DataQueryTransformService, DataTransformInput
from xenix.services.dataset_contracts import PublishDatasetInput
from xenix.services.dataset_service import DatasetService
from xenix.services.llm.tool_protocol import ToolExecutionContext
from xenix.services.preprocessing_worker import InlinePreprocessingWorkerRunner
from xenix.services.storage.models import ConversationThreadRow, ProjectRow

SAMPLE_SQL = """
SELECT setseed(0.42);
SELECT i AS order_id,
       DATE '2026-09-01' + CAST(i % 90 AS INTEGER) AS order_date,
       ['Mapo tofu', 'Rice', 'Cola'][1 + CAST(floor(random() * 3) AS INTEGER)] AS dish,
       round(18 + random() * 40, 2) AS amount
FROM range(200) t(i)
"""


def _sample_request() -> DataSampleInput:
    return DataSampleInput(sql=SAMPLE_SQL, name="Sample orders", explanation="Show basket analysis on sample orders.")


def test_sample_derivation_has_no_inputs_and_keeps_the_script():
    derivation = dataset_derivation(_sample_request(), ToolExecutionContext(thread_id=7, tool_call_message_id=8))
    assert derivation.operation_name == "data.sample"
    assert derivation.inputs == []
    assert set(derivation.parameters_payload) == {"sql", "name"}


def test_sample_is_generated_without_sources_and_registered_in_the_thread_project(storage, app_paths):
    with storage.session_factory() as session:
        session.add(ProjectRow(id=301, name="Noodle shop"))
        session.flush()
        session.add(ConversationThreadRow(id=302, project_id=301, title="Getting started"))
        session.commit()
    worker = InlinePreprocessingWorkerRunner()
    generated = DataQueryTransformService(app_paths, worker_runner=worker).transform(
        DataTransformInput(bindings=[], sql=SAMPLE_SQL, name="Sample orders")
    )
    assert generated.row_count == 200
    assert pd.read_parquet(generated.output_path)["dish"].isin(["Mapo tofu", "Rice", "Cola"]).all()

    published = worker.publish(
        PublishDatasetInput(
            output_path=Path(generated.output_path),
            name="Sample orders",
            summary="Sample",
            derivation=dataset_derivation(_sample_request(), ToolExecutionContext(thread_id=302, tool_call_message_id=None)),
            metadata_payload={"synthetic": True},
        ),
        app_paths,
    )

    dataset = DatasetService(storage.session_factory, app_paths).get_dataset(published.dataset_id)
    assert dataset.project_id == 301
    assert dataset.import_id is None
    detail = AuditQueryService(storage.session_factory).get_detail(AuditReference(kind="dataset", id=dataset.id))
    assert detail.inputs == []
    assert [item.reference.id for item in AuditQueryService(storage.session_factory).list_outputs(ThreadScope(302))] == [
        dataset.id
    ]
