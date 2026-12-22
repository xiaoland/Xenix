"""Materialize user-selected source files before the Harness appends a turn."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from sqlmodel import SQLModel

from ...exceptions import ValidationError
from ..dataset_contracts import DatasetAttachmentInput, RegisterDatasetInput

if TYPE_CHECKING:
    from ..dataset_materialization import DatasetBatch


class SourceAttachmentInput(SQLModel):
    """Transient UI input for a source file that has not yet been imported."""

    file_path: str


def stage_source_attachment(
    batch: DatasetBatch, source: SourceAttachmentInput, *, project_id: int | None,
) -> list[DatasetAttachmentInput]:
    """按工作表顺序准备附件。编号与用户消息一起提交，追加失败时回收副本。"""
    try:
        source_path = Path(source.file_path).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValidationError("The selected source file is no longer available.") from exc
    if not source_path.is_file():
        raise ValidationError("The selected source path is not a file.")
    registered = batch.stage(
        RegisterDatasetInput(source_path=str(source_path), name=source_path.stem, project_id=project_id)
    )
    return [
        DatasetAttachmentInput(
            dataset_id=item.dataset_id,
            name=item.name,
            row_count=item.row_count,
            column_count=item.column_count,
        )
        for item in registered.datasets
    ]
