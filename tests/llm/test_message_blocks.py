"""Canonical writes stay compact even when reading legacy desktop messages."""

from __future__ import annotations

import pytest

from xenix.exceptions import ValidationError
from xenix.services.llm.messages import (
    MAX_BLOCK_TEXT_CHARS,
    DatasetBlock,
    MessageBlock,
    SourceAttachmentBlock,
    TextBlock,
    blocks_from_payload,
    blocks_to_json,
    blocks_to_markdown,
)
from xenix.services.llm.provider_protocol import ProviderResponse


def test_legacy_metadata_is_filtered_before_a_block_is_projected_or_rewritten() -> None:
    blocks = blocks_from_payload(
        {
            "content_blocks": [
                {
                    "type": " dataset ",
                    "dataset_id": 3,
                    "name": " Orders ",
                    "source_path": "private/raw.csv",
                    "preview_columns": ["a"] * 1_000,
                    "row_count": 0,
                },
                {
                    "type": "source-attachment",
                    "artifact_id": 4,
                    "file_name": r"C:\private\raw.csv",
                    "source_format": {"legacy": True},
                    "visible": False,
                },
            ]
        }
    )
    assert blocks == (DatasetBlock(3, "Orders", 0), SourceAttachmentBlock(4, "raw.csv", chatbot_visible=False))
    saved = blocks_to_json(blocks)
    assert saved == [
        {"type": "dataset", "dataset_id": 3, "name": "Orders", "row_count": 0, "column_count": None},
        {"type": "source_attachment", "artifact_id": 4, "file_name": "raw.csv", "chatbot_visible": False},
    ]
    assert blocks_from_payload({"blocks": saved}) == blocks
    assert blocks_to_markdown(blocks) == "Attached dataset (Orders; dataset_id: 3; rows: 0)\nAttached source"


@pytest.mark.parametrize(
    "value",
    [
        {"type": "dataset", "dataset_id": True},
        {"type": "dataset", "dataset_id": 1, "name": r"C:\orders"},
        {"type": "dataset", "dataset_id": 1, "row_count": -1},
        {"type": "source_attachment"},
        {"type": "text", "text": "a" * (MAX_BLOCK_TEXT_CHARS + 1)},
        {"type": "markdown", "text": 1},
    ],
)
def test_decoding_cannot_bypass_constructor_invariants(value) -> None:
    with pytest.raises(ValidationError):
        MessageBlock.from_json(value)


def test_legacy_provider_derives_text_once_and_preserves_nontext_blocks() -> None:
    response = ProviderResponse(
        assistant_content_blocks=[
            {"type": "text", "text": "One"},
            {"type": "dataset", "dataset_id": 12},
            {"type": "markdown", "text": "**Two**"},
        ]
    )
    (item,) = response.output_items
    assert item.text == "One\n**Two**"
    assert item.content_blocks[:2] == (TextBlock("One"), DatasetBlock(12))
