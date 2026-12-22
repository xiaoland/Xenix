"""Resolve names, provenance and zero-based selections without importing a dataframe or file reader."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TypedDict

from ..exceptions import ValidationError

_PANDAS_UNNAMED_PATTERN = re.compile(r"^Unnamed:\s*\d+(?:_level_\d+)?$")
_POLARS_UNNAMED_PATTERN = re.compile(r"^__UNNAMED__\d+$")
_PANDAS_DUPLICATE_SUFFIX_PATTERN = re.compile(r"^(?P<base>.+)\.(?P<suffix>[1-9]\d*)$")
_POLARS_DUPLICATE_SUFFIX_PATTERN = re.compile(r"^(?P<base>.+)_duplicated_(?P<suffix>\d+)$")
_MAX_STABLE_COLUMN_NAME_LENGTH = 120


@dataclass(frozen=True)
class TabularColumnSchema:
    index: int
    tool_name: str
    source_name: str | None
    loader_name: str | None
    name_source: str


@dataclass(frozen=True)
class TabularSchema:
    columns: list[TabularColumnSchema]
    resolver_version: int = 1

    def resolve_indexes(self, values: object, *, field_name: str) -> list[str]:
        """A batch of positional selections uses one schema, in caller order. Role owners decide uniqueness."""
        if not isinstance(values, list):
            raise ValidationError(f"{field_name} must be a list.")
        if not values:
            raise ValidationError(f"{field_name} cannot be empty.")
        return [resolve_tabular_column_index(self, value, field_name=field_name) for value in values]


@dataclass(frozen=True)
class _Header:
    index: int
    text: str
    loader_name: str | None
    is_empty: bool
    is_loader_placeholder: bool
    is_unstable: bool


def reconcile_tabular_schema_to_loaded_columns(
    header_schema: TabularSchema,
    loaded_columns: Sequence[object],
) -> TabularSchema:
    """Keep header authority where possible, but never name invisible columns.

    ``loaded_columns`` may come from an already-loaded Pandas/Polars frame or
    from a lightweight spreadsheet header scan.  It is only used to reconcile
    visible positional width when the header-only reader omitted trailing
    malformed cells.
    """

    if len(header_schema.columns) == len(loaded_columns):
        return header_schema

    loaded_schema = resolve_tabular_schema(loaded_columns)
    if len(loaded_columns) < len(header_schema.columns):
        return loaded_schema

    merged_columns = [
        *header_schema.columns,
        *loaded_schema.columns[len(header_schema.columns):],
    ]
    normalized_names = [_normalize_column_name(column.tool_name) for column in merged_columns]
    if len(set(normalized_names)) != len(normalized_names):
        return loaded_schema
    return TabularSchema(
        columns=merged_columns,
        resolver_version=header_schema.resolver_version,
    )


def resolve_tabular_schema(column_names: Iterable[object]) -> TabularSchema:
    inspected = [_inspect_column_name(value, index) for index, value in enumerate(column_names)]
    duplicate_names = _duplicate_normalized_names(inspected)
    pandas_duplicate_indexes = _pandas_duplicate_suffix_indexes(inspected)
    reasons = [_generated_name_reason(item, duplicate_names, pandas_duplicate_indexes) for item in inspected]
    preserved = {
        _normalize_column_name(item.text): index
        for index, item in enumerate(inspected)
        if reasons[index] is None
    }
    generated = [index for index, reason in enumerate(reasons) if reason is not None]
    # A displaced source name claims its own positional name in turn.
    # Each preserved column can be displaced only once.
    while generated:
        index = generated.pop()
        displaced = preserved.pop(_generated_column_name(index), None)
        if displaced is not None:
            reasons[index] = reasons[displaced] = "generated_tool_name_conflict"
            generated.append(displaced)

    return TabularSchema(
        columns=[
            TabularColumnSchema(
                index=index,
                tool_name=_generated_column_name(index) if reason else item.text,
                source_name=None if item.is_loader_placeholder or item.is_empty else item.text,
                loader_name=item.loader_name,
                name_source=reason or "preserved_source_name",
            )
            for index, (item, reason) in enumerate(zip(inspected, reasons, strict=True))
        ]
    )


def tabular_schema_tool_names(schema: TabularSchema) -> list[str]:
    """Return canonical executable names in their source-column order."""

    return [column.tool_name for column in schema.columns]


def resolve_tabular_column_index(
    schema: TabularSchema,
    value: object,
    field_name: str = "column_index",
) -> str:
    """Resolve one strict zero-based index to a canonical ``tool_name``.

    Selection policies (for example duplicate selected indexes or a text/ID
    collision) belong to the caller.  This primitive only validates the
    index's type and range and supplies field-specific error context.
    """

    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field_name} must be a zero-based integer column index.")
    if value < 0 or value >= len(schema.columns):
        raise ValidationError(
            f"{field_name} index {value} is outside the available zero-based column range."
        )
    return schema.columns[value].tool_name


class ColumnPayload(TypedDict):
    index: int
    tool_name: str
    source_name: str | None
    loader_name: str | None
    name_source: str


class SchemaPayload(TypedDict):
    resolver_version: int
    columns: list[ColumnPayload]


def tabular_schema_payload(schema: TabularSchema) -> SchemaPayload:
    return {
        "resolver_version": schema.resolver_version,
        "columns": [
            {
                "index": column.index,
                "tool_name": column.tool_name,
                "source_name": column.source_name,
                "loader_name": column.loader_name,
                "name_source": column.name_source,
            }
            for column in schema.columns
        ],
    }


def _inspect_column_name(value: object, index: int) -> _Header:
    is_empty = value is None or (isinstance(value, str) and not value.strip())
    text = "" if value is None else str(value).strip()
    return _Header(
        index=index,
        text=text,
        loader_name=None if is_empty else str(value),
        is_empty=is_empty,
        is_loader_placeholder=_is_known_loader_placeholder(text),
        is_unstable=_is_unstable_column_name(value, text),
    )


def _generated_name_reason(
    item: _Header,
    duplicate_names: set[str],
    pandas_duplicate_indexes: set[int],
) -> str | None:
    normalized = _normalize_column_name(item.text)
    if item.is_empty:
        return "generated_empty_name"
    if item.is_loader_placeholder:
        return "generated_loader_placeholder"
    if item.index in pandas_duplicate_indexes:
        return "generated_loader_duplicate"
    if normalized in duplicate_names:
        return "generated_duplicate_name"
    if item.is_unstable:
        return "generated_unstable_name"
    return None


def _is_known_loader_placeholder(value: str) -> bool:
    return bool(_PANDAS_UNNAMED_PATTERN.match(value) or _POLARS_UNNAMED_PATTERN.match(value))


def _is_unstable_column_name(raw_value: object, text: str) -> bool:
    if not isinstance(raw_value, str):
        return True
    if len(text) > _MAX_STABLE_COLUMN_NAME_LENGTH:
        return True
    if "\n" in text or "\r" in text:
        return True
    return any(ord(char) < 32 for char in text)


def _duplicate_normalized_names(items: list[_Header]) -> set[str]:
    counts: dict[str, int] = {}
    for item in items:
        normalized = _normalize_column_name(item.text)
        if normalized:
            counts[normalized] = counts.get(normalized, 0) + 1
    return {name for name, count in counts.items() if count > 1}


def _pandas_duplicate_suffix_indexes(items: list[_Header]) -> set[int]:
    normalized_names = {_normalize_column_name(item.text) for item in items}
    duplicate_indexes: set[int] = set()
    for item in items:
        match = _PANDAS_DUPLICATE_SUFFIX_PATTERN.match(item.text)
        polars_match = _POLARS_DUPLICATE_SUFFIX_PATTERN.match(item.text)
        base = match.group("base") if match else polars_match.group("base") if polars_match else None
        if base is not None and _normalize_column_name(base) in normalized_names:
            duplicate_indexes.add(item.index)
    return duplicate_indexes


def _normalize_column_name(value: str) -> str:
    return value.strip().casefold()


def _generated_column_name(index: int) -> str:
    return f"column_{index + 1}"
