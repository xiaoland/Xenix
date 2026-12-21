import pytest

from xenix.services.agent._data_derivation import dataset_derivation
from xenix.services.agent.tool_inputs import DataCleanInput, DataIntegrateInput, DataTokenizeInput, DataTransformInput
from xenix.services.llm.tool_protocol import ToolExecutionContext


@pytest.mark.parametrize(
    ("input_model", "arguments", "operation", "sources", "retained"),
    [
        (DataCleanInput, {"dataset_id": 12}, "data.clean", [(12, "input")], {"operations"}),
        (DataIntegrateInput, {"dataset_ids": [12, 10, 12]}, "data.integrate", [(12, None), (10, None), (12, None)], set()),
        (
            DataTransformInput, {"datasets": {"a": 10, "b": 10}, "sql": "select * from a"},
            "data.transform", [(10, "a"), (10, "b")], {"sql", "column_reference"},
        ),
        (
            DataTokenizeInput,
            {
                "dataset_id": 10, "text_column_index": 0, "custom_dictionary_dataset_ids": [12, 11],
                "stopword_dataset_ids": [13], "tokenizer_profile": "multilingual_business_v1",
            },
            "data.tokenize", [(10, "input"), (12, "custom_dictionary"), (11, "custom_dictionary"), (13, "stopwords")],
            {"text_column_index", "tokenizer_profile", "phrase_mode", "output"},
        ),
    ],
)
def test_dataset_derivation_separates_sources_from_parameters(input_model, arguments, operation, sources, retained):
    context = ToolExecutionContext(thread_id=91, tool_call_message_id=93)
    request = input_model(**arguments, explanation="Keep source lineage.")
    result = dataset_derivation(request, context)
    assert result.operation_name == operation
    assert [(item.dataset_id, item.alias) for item in result.inputs] == sources
    assert set(result.parameters_payload) == retained
    assert result.agent_explanation == request.explanation
    assert (result.origin_thread_id, result.tool_call_message_id) == (91, 93)
