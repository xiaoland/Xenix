from __future__ import annotations

from sqlalchemy.engine import Connection

from ....exceptions import ValidationError
from ._helpers import _table_columns, _table_names

# Columns added by each deployed edge. A later source must retain every earlier column.
_ADDITIONS: dict[int, dict[str, list[str]]] = {
    15: {
        "conversation_thread": ["created_at", "id", "selected_fq_model_key", "system_prompt", "title", "updated_at"],
        "conversation_message": ["content_payload", "created_at", "id", "kind", "sequence_index", "thread_id"],
        "artifact": ["absolute_path", "created_at", "id", "kind", "metadata_payload", "ready_to_open", "title"],
    },
    16: {
        "knowledge_document": [
            "active",
            "canonical_generation_id",
            "created_at",
            "id",
            "library_id",
            "source_artifact_id",
            "title",
            "updated_at",
        ],
        "knowledge_unit": [
            "canonical_generation_id",
            "created_at",
            "document_id",
            "id",
            "locator_payload",
            "ordinal",
            "search_text",
            "text",
        ],
        "knowledge_unit_fts": ["search_text", "title", "unit_id"],
        "knowledge_import": [
            "canonical_path",
            "created_at",
            "document_id",
            "error_code",
            "error_summary",
            "id",
            "library_id",
            "original_file_name",
            "reused_existing",
            "source_artifact_id",
            "source_format",
            "source_sha256",
            "status",
            "updated_at",
        ],
    },
    17: {"knowledge_document": ["canonical_path", "source_format", "source_sha256"]},
    18: {
        "knowledge_vector_generation": [
            "corpus_fingerprint",
            "created_at",
            "dimensions",
            "distance_metric",
            "id",
            "library_id",
            "model",
            "profile_fingerprint",
            "provider_key",
            "relative_path",
            "unit_count",
        ]
    },
    19: {
        "knowledge_document": ["retrieval_generation_id", "retrieval_status"],
        "knowledge_import": [
            "attempt_number",
            "cancel_requested",
            "canonical_generation_id",
            "content_ir_sha256",
            "envelope_sha256",
            "phase",
            "planned_document_id",
            "retry_of",
            "retryable",
        ],
        "knowledge_canonical_generation": [
            "compatibility_state",
            "content_ir_sha256",
            "created_at",
            "display_name",
            "document_id",
            "envelope_sha256",
            "id",
            "import_id",
            "library_id",
            "media_type",
            "pipeline_payload",
            "relative_path",
            "schema_version",
            "source_artifact_id",
            "source_format",
            "source_sha256",
            "warnings_payload",
        ],
        "knowledge_derivation": [
            "attempt_number",
            "canonical_generation_id",
            "created_at",
            "document_id",
            "error_code",
            "error_summary",
            "id",
            "import_id",
            "phase",
            "retry_of",
            "retryable",
            "status",
            "updated_at",
        ],
    },
    21: {
        "knowledge_index_task": [
            "corpus_fingerprint",
            "created_at",
            "error_code",
            "error_summary",
            "id",
            "index_kinds_payload",
            "library_id",
            "phase",
            "profile_fingerprint",
            "status",
            "trigger",
            "updated_at",
            "vector_generation_id",
        ]
    },
    22: {
        "knowledge_document": ["retrieval_content_fingerprint", "retrieval_projection_version", "retrieval_unit_count"],
        "knowledge_vector_generation": ["corpus_fingerprint_schema"],
    },
}


def require_knowledge_source_shape(connection: Connection, version: int) -> None:
    """Reject incomplete databases before advancing a deployed Knowledge edge."""

    required: dict[str, set[str]] = {}
    for introduced, tables_by_version in _ADDITIONS.items():
        if introduced <= version:
            for table, names in tables_by_version.items():
                required.setdefault(table, set()).update(names)
    tables = _table_names(connection)
    missing_tables = sorted(set(required) - tables)
    if missing_tables:
        raise ValidationError(f"Unsupported v{version} database: missing required tables " + ", ".join(missing_tables))
    for table_name, columns in required.items():
        missing_columns = sorted(columns - _table_columns(connection, table_name))
        if missing_columns:
            raise ValidationError(
                f"Unsupported v{version} database: {table_name} is missing columns " + ", ".join(missing_columns)
            )
