"""Audit lineage for datasets produced by data tools. Paths and staged files never enter parameters."""

from ..dataset_contracts import DatasetDerivationInput, DatasetDerivationSourceInput
from ..llm.tool_protocol import ToolExecutionContext
from .tool_inputs import DataCleanInput, DataIntegrateInput, DataSampleInput, DataTokenizeInput, DataTransformInput


def dataset_derivation(
    request: DataCleanInput | DataIntegrateInput | DataSampleInput | DataTokenizeInput | DataTransformInput,
    context: ToolExecutionContext,
) -> DatasetDerivationInput:
    """Keep each dataset reference once per role, preserving submitted order and SQL aliases."""
    if isinstance(request, DataSampleInput):
        operation = "data.sample"
        references: set[str] = set()
        sources: list[DatasetDerivationSourceInput] = []
    elif isinstance(request, DataIntegrateInput):
        operation = "data.integrate"
        references = {"dataset_ids"}
        sources = [DatasetDerivationSourceInput(dataset_id=key) for key in request.dataset_ids]
    elif isinstance(request, DataTransformInput):
        operation = "data.transform"
        references = {"datasets"}
        sources = [
            DatasetDerivationSourceInput(dataset_id=key, alias=alias) for alias, key in request.datasets.items()
        ]
    else:
        operation = "data.clean"
        references = {"dataset_id"}
        sources = [DatasetDerivationSourceInput(dataset_id=request.dataset_id, alias="input")]
        if isinstance(request, DataTokenizeInput):
            operation = "data.tokenize"
            references.update({"custom_dictionary_dataset_ids", "stopword_dataset_ids"})
            sources.extend(
                DatasetDerivationSourceInput(dataset_id=key, alias="custom_dictionary")
                for key in request.custom_dictionary_dataset_ids
            )
            sources.extend(
                DatasetDerivationSourceInput(dataset_id=key, alias="stopwords") for key in request.stopword_dataset_ids
            )
    return DatasetDerivationInput(
        operation_name=operation,
        agent_explanation=request.explanation,
        inputs=sources,
        parameters_payload=request.model_dump(mode="json", exclude=references | {"explanation"}, exclude_none=True),
        tool_call_message_id=context.tool_call_message_id,
        origin_thread_id=context.thread_id,
    )
