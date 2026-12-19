from xenix.services.llm.xenix_table_text import render_xenix_table_tool_result


def test_generated_table_identifiers_precede_previews_and_distinguish_unchanged_inputs():
    payload = {
        "dataset_id": 42, "artifact_id": 73, "source_dataset_id": 8,
        "inspection": {"preview_columns": ["dataset_id"], "preview_rows": [[99]]},
    }
    text = render_xenix_table_tool_result(tool_name="data.transform", status="succeeded", payload=payload)
    assert text is not None
    assert text.splitlines()[:3] == ["tool: data.transform", "dataset_id: 42", "artifact_id: 73"]
    unchanged = render_xenix_table_tool_result(tool_name="data.clean", status="succeeded", payload={"dataset_id": 8})
    assert unchanged is not None
    assert unchanged.splitlines()[:2] == ["tool: data.clean", "dataset_id: 8"]
    assert "artifact_id:" not in unchanged
