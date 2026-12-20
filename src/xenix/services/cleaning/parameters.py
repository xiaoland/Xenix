"""Resolve parameters against the current frame, including column identity."""

from __future__ import annotations

import unicodedata
from typing import Any

import pandas as pd
from pandas.api.types import is_bool_dtype, is_numeric_dtype

from ...exceptions import ValidationError
from ..tabular import resolve_tabular_column_index, resolve_tabular_schema
from .catalog import Columns, Operation


def resolve_columns(frame: pd.DataFrame, operation: Operation, params: dict[str, Any]) -> list[str]:
    """列身份相对于本步输入。只有允许省略选择器的步骤才回退到当前全部列。"""
    if operation.columns is Columns.NONE:
        return []
    if operation.columns is Columns.ONE:
        return [_resolve_single_column(frame, params, operation.name)]
    columns = _resolve_column_list_reference(
        frame, params, operation.name, required=operation.columns is Columns.MANY,
    )
    if operation.numeric_only:
        for column in columns:
            if not is_numeric_dtype(frame[column]) or is_bool_dtype(frame[column]):
                raise ValidationError(f"Column '{column}' must be numeric for {operation.name}.")
    return columns


def _resolve_single_column(frame: pd.DataFrame, params: dict[str, Any], operation_name: str) -> str:
    active_keys = _active_reference_keys(
        params,
        ("column_index", "column_name", "column"),
    )
    if len(active_keys) > 1:
        raise ValidationError(f"{operation_name}.params must use either column_index or column_name, not both.")
    if not active_keys:
        raise ValidationError(f"{operation_name}.params requires column_index or column_name.")
    key = active_keys[0]
    if key == "column_index":
        return _column_at_index(
            frame,
            params.get(key),
            f"{operation_name}.params.column_index",
        )
    return _require_column(frame, str(params.get(key) or ""), f"{operation_name}.params.{key}")


def _resolve_column_list_reference(
    frame: pd.DataFrame,
    params: dict[str, Any],
    operation_name: str,
    *,
    required: bool,
) -> list[str]:
    active_keys = _active_reference_keys(
        params,
        ("column_indexes", "column_names", "columns"),
    )
    if len(active_keys) > 1:
        raise ValidationError(f"{operation_name}.params must use either column_indexes or column_names, not both.")
    if not active_keys:
        if required:
            raise ValidationError(f"{operation_name}.params requires column_indexes or column_names.")
        return [str(column) for column in frame.columns]
    key = active_keys[0]
    values = params.get(key)
    if not isinstance(values, list):
        raise ValidationError(f"{operation_name}.params.{key} must be a list.")
    if key == "column_indexes":
        if not values:
            raise ValidationError(f"{operation_name}.params.column_indexes cannot be empty.")
        return [_column_at_index(frame, value, f"{operation_name}.params.column_indexes") for value in values]
    return _require_columns(frame, values, f"{operation_name}.params.{key}")


def _active_reference_keys(params: dict[str, Any], keys: tuple[str, ...]) -> list[str]:
    return [key for key in keys if key in params and params.get(key) is not None]


def _column_at_index(frame: pd.DataFrame, value: Any, field_name: str) -> str:
    schema = resolve_tabular_schema(frame.columns)
    return resolve_tabular_column_index(schema, value, field_name=field_name)


def normalize_column_name_base(
    value: str,
    index: int,
    *,
    ascii_lower: bool = True,
) -> tuple[str, bool]:
    normalized = unicodedata.normalize("NFKC", str(value or "").strip())
    parts: list[str] = []
    previous_was_separator = False
    for char in normalized:
        if char.isalnum():
            if ascii_lower and "A" <= char <= "Z":
                char = char.lower()
            parts.append(char)
            previous_was_separator = False
        elif not previous_was_separator:
            parts.append("_")
            previous_was_separator = True
    candidate = "".join(parts).strip("_")
    if not candidate:
        return f"column_{index + 1}", True
    return candidate, False


def dedupe_normalized_names(bases: list[str]) -> tuple[list[str], list[dict[str, Any]]]:
    used: set[str] = set()
    seen_by_base: dict[str, int] = {}
    names: list[str] = []
    collisions: list[dict[str, Any]] = []
    for index, base in enumerate(bases):
        count = seen_by_base.get(base, 0) + 1
        seen_by_base[base] = count
        candidate = base if count == 1 else f"{base}_{count}"
        while candidate in used:
            count += 1
            seen_by_base[base] = count
            candidate = f"{base}_{count}"
        if candidate != base:
            collisions.append(
                {
                    "column_index": index,
                    "base_name": base,
                    "resolved_name": candidate,
                }
            )
        names.append(candidate)
        used.add(candidate)
    return names, collisions


def normalized_unique_column_name(value: str, used_names: set[str]) -> str:
    base, _was_empty = normalize_column_name_base(value, len(used_names), ascii_lower=True)
    candidate = base
    suffix = 2
    while candidate in used_names:
        candidate = f"{base}_{suffix}"
        suffix += 1
    return candidate


def to_boolean(series: pd.Series) -> pd.Series:
    true_values = {"true", "t", "yes", "y", "1"}
    false_values = {"false", "f", "no", "n", "0"}

    def convert(value: Any) -> bool | None:
        if pd.isna(value):
            return None
        if isinstance(value, bool):
            return value
        normalized = str(value).strip().lower()
        if normalized in true_values:
            return True
        if normalized in false_values:
            return False
        return None

    return series.map(convert).astype("boolean")


def _require_columns(frame: pd.DataFrame, columns: list[str], field_name: str) -> list[str]:
    normalized = [_require_column(frame, column, field_name) for column in columns if str(column).strip()]
    if not normalized:
        raise ValidationError(f"{field_name} cannot be empty.")
    return normalized


def _require_column(frame: pd.DataFrame, column: str, field_name: str) -> str:
    normalized = str(column or "").strip()
    if not normalized:
        raise ValidationError(f"{field_name} cannot be empty.")
    if normalized not in frame.columns:
        raise ValidationError(f"Column '{normalized}' does not exist.")
    return normalized
