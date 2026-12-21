"""Bind user-selected dictionaries and stopwords to the exact files a worker will consume."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypedDict

from ..exceptions import DatasetSourceMissingError, ValidationError
from .data_tokenization_contracts import StagedTextResourceInput, TextResourceSelection
from .dataset_inspection import InspectDatasetInput

if TYPE_CHECKING:
    from .dataset_service import DatasetService


class StagedTextResources(TypedDict):
    custom_dictionary_resources: list[StagedTextResourceInput]
    stopword_resources: list[StagedTextResourceInput]


def stage_text_resources(
    datasets: DatasetService,
    selection: TextResourceSelection,
    *,
    project_id: int,
    purpose: Literal["training", "tokenization"],
) -> StagedTextResources:
    """Preserve role order. Missing training files have a separate recovery path from invalid tool inputs."""
    def stage(dataset_id: int) -> StagedTextResourceInput:
        dataset = datasets.get_dataset(dataset_id)
        if dataset.project_id != project_id:
            owner = "training" if purpose == "training" else "input Dataset"
            raise ValidationError(f"Text preparation resources must belong to the {owner} project.")
        path = Path(dataset.source_path).resolve()
        if not path.is_file():
            error = DatasetSourceMissingError if purpose == "training" else ValidationError
            raise error("Text preparation resource source file is missing.")
        inspection = datasets.inspect_source_file(InspectDatasetInput(source_path=str(path)))
        if inspection.column_count != 1 or not 1 <= inspection.row_count <= 20_000:
            raise ValidationError("Each text preparation resource must contain one term column and 1-20,000 rows.")
        with path.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        return StagedTextResourceInput(dataset_id=dataset.id, absolute_path=str(path), source_sha256=digest)

    return StagedTextResources(
        custom_dictionary_resources=[stage(key) for key in selection.custom_dictionary_dataset_ids],
        stopword_resources=[stage(key) for key in selection.stopword_dataset_ids],
    )
