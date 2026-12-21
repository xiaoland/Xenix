from __future__ import annotations

import difflib
import unicodedata
from collections.abc import Mapping, Sequence

from pydantic import ValidationError as SchemaError

from ...exceptions import ValidationError
from ..ml.types import ColumnRoleBinding, ColumnRoleKind, ModelRoleSchema
from ..tabular import TabularSchema, resolve_tabular_column_index, resolve_tabular_schema

_COLUMN_NAME_NORMALIZATION_TRANSLATION = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u00a0": " ",
    }
)


def normalize_role_bindings(
    raw_bindings: Sequence[object],
    *,
    train_role_schema: ModelRoleSchema | None,
    inspection_column_names: list[str] | None = None,
) -> list[ColumnRoleBinding]:
    """Resolve indexes only at creation. Recheck the chosen model's roles when reusing a saved binding."""
    if not raw_bindings:
        raise ValidationError("At least one column role binding is required.")
    schema = resolve_tabular_schema(inspection_column_names) if inspection_column_names is not None else None
    definitions = {role.name: role for role in train_role_schema.roles} if train_role_schema else {}
    normalized: list[ColumnRoleBinding] = []
    seen: set[str] = set()
    for payload in raw_bindings:
        binding = _parse_assignment(payload, schema)
        role = binding.role
        if role in seen:
            raise ValidationError(f"Duplicate column role binding '{role}' is not allowed.")
        seen.add(role)
        definition = definitions.get(role)
        if definition is None and train_role_schema is not None and not train_role_schema.additional_roles:
            raise ValidationError(f"Column role '{role}' is not accepted by the selected model.")
        if definition is not None:
            if binding.role_kind is not None and binding.role_kind != definition.kind:
                raise ValidationError(f"Column role '{role}' must use role kind '{definition.kind.value}'.")
            binding.role_kind = definition.kind
            binding.required = definition.required
        elif binding.role_kind is None:
            binding.role_kind = (
                ColumnRoleKind.SINGLE_COLUMN if len(binding.columns) == 1 else ColumnRoleKind.MANY_COLUMNS
            )
        if binding.role_kind is ColumnRoleKind.SINGLE_COLUMN and len(binding.columns) != 1:
            raise ValidationError(f"Column role '{role}' must bind exactly one column.")
        normalized.append(binding)

    missing = [role.name for role in definitions.values() if role.required and role.name not in seen]
    if missing:
        raise ValidationError(f"Missing required column roles: {', '.join(missing)}.")
    return normalized


def _parse_assignment(payload: object, schema: TabularSchema | None) -> ColumnRoleBinding:
    if not isinstance(payload, Mapping):
        raise ValidationError("Column role bindings must be valid role binding objects.")
    indexes = payload.get("column_indexes")
    if indexes is not None:
        if payload.get("columns") is not None:
            raise ValidationError("Column role bindings must use either columns or column_indexes, not both.")
        if schema is None:
            raise ValidationError("Column indexes can only be resolved while creating a column binding.")
        label = str(payload.get("role") or "").strip() or "<unnamed>"
        field = f"Column role '{label}' column_indexes"
        if not isinstance(indexes, list):
            raise ValidationError(f"{field} must be a list.")
        if not indexes:
            raise ValidationError(f"{field} cannot be empty.")
        columns = [resolve_tabular_column_index(schema, index, field_name=field) for index in indexes]
        payload = {**payload, "columns": columns}
    elif payload.get("columns") is None:
        raise ValidationError("Column role bindings require columns or column_indexes.")

    try:
        binding = ColumnRoleBinding.model_validate(payload)
    except SchemaError as exc:
        raise ValidationError("Column role bindings must be valid role binding objects.") from exc
    binding.role = binding.role.strip()
    if not binding.role:
        raise ValidationError("Column role binding names cannot be empty.")
    binding.columns = [column.strip() for column in binding.columns if column.strip()]
    if not binding.columns:
        raise ValidationError(f"Column role '{binding.role}' must bind at least one column.")
    if len(set(binding.columns)) != len(binding.columns):
        raise ValidationError(f"Duplicate columns are not allowed for role '{binding.role}'.")
    return binding


def validate_role_columns(bindings: list[ColumnRoleBinding], available_columns: list[str], *, stored: bool) -> None:
    """A physical column can serve one role. Only a new binding can be repaired by a name suggestion."""
    available = set(available_columns)
    assignments: dict[str, str] = {}
    missing: dict[str, list[str]] = {}
    for binding in bindings:
        for column in binding.columns:
            if column not in available:
                missing.setdefault(binding.role, []).append(column)
                continue
            if column in assignments:
                raise ValidationError(
                    f"Column '{column}' cannot be bound to multiple roles: '{assignments[column]}' and '{binding.role}'."
                )
            assignments[column] = binding.role
    if missing:
        if stored:
            raise ValidationError("The stored column binding is invalid for the current dataset file.")
        raise ValidationError(
            column_binding_error_message(missing_by_role=missing, available_columns=available_columns)
        )


def normalize_columns(columns: list[str], label: str) -> list[str]:
    normalized = [column.strip() for column in columns if column.strip()]
    if not normalized:
        raise ValidationError(f"At least one {label} column must be selected.")
    if len(set(normalized)) != len(normalized):
        raise ValidationError(f"Duplicate {label} columns are not allowed.")
    return normalized


def column_binding_error_message(
    *,
    missing_by_role: dict[str, list[str]],
    available_columns: list[str],
) -> str:
    lines = ["Bound columns must exist in the dataset."]
    missing_columns: list[str] = []
    for role, columns in missing_by_role.items():
        missing_columns.extend(columns)
        lines.append(f"Missing columns for role '{role}': {format_column_names(columns)}.")
    suggestions = column_name_suggestions(missing_columns, available_columns)
    if suggestions:
        lines.append("Closest available column suggestions:")
        for missing, matches in suggestions.items():
            lines.append(f"- `{missing}` -> {format_column_names(matches)}")
    lines.append(f"Available columns: {format_column_names(available_columns)}.")
    lines.append("Use the exact column names returned by data.query or dataset inspection.")
    return "\n".join(lines)


def format_column_names(columns: list[str]) -> str:
    return ", ".join(f"`{column}`" for column in columns) if columns else "none"


def column_name_suggestions(missing_columns: list[str], available_columns: list[str]) -> dict[str, list[str]]:
    available_by_normalized: dict[str, list[str]] = {}
    for column in available_columns:
        available_by_normalized.setdefault(_normalize_column_name_for_match(column), []).append(column)

    suggestions: dict[str, list[str]] = {}
    normalized_available = list(available_by_normalized)
    for missing in missing_columns:
        normalized_missing = _normalize_column_name_for_match(missing)
        matches = list(available_by_normalized.get(normalized_missing) or [])
        if not matches:
            close_keys = difflib.get_close_matches(normalized_missing, normalized_available, n=3, cutoff=0.84)
            for key in close_keys:
                matches.extend(available_by_normalized[key])
        if matches:
            suggestions[missing] = matches[:3]
    return suggestions


def _normalize_column_name_for_match(value: str) -> str:
    return unicodedata.normalize("NFKC", value).translate(_COLUMN_NAME_NORMALIZATION_TRANSLATION).casefold().strip()
