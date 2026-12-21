"""Column assignments shared by dataset admission, worker requests and retained models."""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class ColumnRoleKind(StrEnum):
    SINGLE_COLUMN = "single_column"
    MANY_COLUMNS = "many_columns"


class ColumnRoleBinding(BaseModel):
    """Resolved column names in selection order. Only admission may resolve indexes against a dataset."""

    role: str
    columns: list[str] = Field(default_factory=list)
    role_kind: ColumnRoleKind | None = None
    required: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)


def columns_for(bindings: Sequence[ColumnRoleBinding], role: str) -> list[str]:
    """Return a copy so a model cannot change the assignments of a later evaluation."""
    for binding in bindings:
        if binding.role == role:
            return list(binding.columns)
    return []
