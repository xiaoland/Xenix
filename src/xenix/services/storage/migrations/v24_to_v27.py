from __future__ import annotations

from sqlalchemy.engine import Connection, Engine

from ._helpers import _table_columns, _table_names


def migrate_v23_to_v24(engine: Engine) -> int:
    """Add immutable Dataset identity to newly created ML column bindings."""

    with engine.begin() as connection:
        tables = _table_names(connection)
        if "dataset_column_binding" in tables:
            columns = _table_columns(connection, "dataset_column_binding")
            if "dataset_snapshot_payload" not in columns:
                connection.exec_driver_sql(
                    "ALTER TABLE dataset_column_binding ADD COLUMN dataset_snapshot_payload JSON"
                )
        connection.exec_driver_sql("PRAGMA user_version=24")
    return 24


def migrate_v24_to_v25(engine: Engine) -> int:
    """Link ready ML task outputs to their one public Artifact identity."""

    with engine.begin() as connection:
        tables = _table_names(connection)
        if "ml_task_artifact" in tables:
            columns = _table_columns(connection, "ml_task_artifact")
            if "artifact_id" not in columns:
                connection.exec_driver_sql(
                    "ALTER TABLE ml_task_artifact ADD COLUMN artifact_id VARCHAR REFERENCES artifact(id)"
                )
                connection.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS ix_ml_task_artifact_artifact_id ON ml_task_artifact (artifact_id)"
                )
        connection.exec_driver_sql("PRAGMA user_version=25")
    return 25


def migrate_v25_to_v26(engine: Engine) -> int:
    """Add authoritative Dataset derivation records and ordered input edges."""

    with engine.begin() as connection:
        connection.exec_driver_sql(
            """
            CREATE TABLE dataset_derivation (
                dataset_id VARCHAR NOT NULL PRIMARY KEY,
                operation_name VARCHAR NOT NULL,
                parameters_payload JSON NOT NULL,
                agent_explanation VARCHAR,
                tool_call_message_id VARCHAR,
                created_at DATETIME NOT NULL,
                FOREIGN KEY(dataset_id) REFERENCES dataset (id)
            )
            """
        )
        connection.exec_driver_sql(
            "CREATE INDEX ix_dataset_derivation_operation_name ON dataset_derivation (operation_name)"
        )
        connection.exec_driver_sql(
            "CREATE INDEX ix_dataset_derivation_tool_call_message_id ON dataset_derivation (tool_call_message_id)"
        )
        connection.exec_driver_sql(
            """
            CREATE TABLE dataset_derivation_input (
                id VARCHAR NOT NULL PRIMARY KEY,
                derivation_dataset_id VARCHAR NOT NULL,
                input_dataset_id VARCHAR NOT NULL,
                input_position INTEGER NOT NULL,
                alias VARCHAR,
                CONSTRAINT uq_dataset_derivation_input_position
                    UNIQUE (derivation_dataset_id, input_position),
                FOREIGN KEY(derivation_dataset_id) REFERENCES dataset_derivation (dataset_id),
                FOREIGN KEY(input_dataset_id) REFERENCES dataset (id)
            )
            """
        )
        connection.exec_driver_sql(
            "CREATE INDEX ix_dataset_derivation_input_derivation_dataset_id "
            "ON dataset_derivation_input (derivation_dataset_id)"
        )
        connection.exec_driver_sql(
            "CREATE INDEX ix_dataset_derivation_input_input_dataset_id ON dataset_derivation_input (input_dataset_id)"
        )
        connection.exec_driver_sql("PRAGMA user_version=26")
    return 26


_KNOWLEDGE_JOB_STATUS_CASE = (
    "CASE status "
    "WHEN 'pending' THEN 'queued' "
    "WHEN 'queued' THEN 'queued' "
    "WHEN 'running' THEN 'running' "
    "WHEN 'succeeded' THEN 'succeeded' "
    "WHEN 'canonical_ready' THEN 'succeeded' "
    "WHEN 'retrieval_ready' THEN 'succeeded' "
    "WHEN 'reused' THEN 'succeeded' "
    "WHEN 'failed' THEN 'failed' "
    "WHEN 'needs_attention' THEN 'failed' "
    "WHEN 'cancelled' THEN 'cancelled' "
    "ELSE 'queued' END"
)


def migrate_v26_to_v27(engine: Engine) -> int:
    """Add the unified Job table and backfill jobs from domain authorities."""

    with engine.begin() as connection:
        connection.exec_driver_sql(
            """
            CREATE TABLE job (
                id VARCHAR NOT NULL PRIMARY KEY,
                domain VARCHAR NOT NULL,
                kind VARCHAR NOT NULL,
                reference VARCHAR NOT NULL,
                status VARCHAR NOT NULL,
                phase VARCHAR NOT NULL,
                error_summary VARCHAR,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                started_at DATETIME,
                finished_at DATETIME,
                CONSTRAINT uq_job_domain_reference UNIQUE (domain, reference)
            )
            """
        )
        for column in ("domain", "kind", "reference", "status"):
            connection.exec_driver_sql(f"CREATE INDEX ix_job_{column} ON job ({column})")
        _backfill_jobs(connection)
        connection.exec_driver_sql("PRAGMA user_version=27")
    return 27


def _backfill_jobs(connection: Connection) -> None:
    tables = {
        str(row[0]) for row in connection.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'").all()
    }
    if "ml_task" in tables:
        connection.exec_driver_sql(
            """
            INSERT INTO job (id, domain, kind, reference, status, phase,
                             error_summary, created_at, updated_at, started_at, finished_at)
            SELECT id, 'ml', task_type, id,
                   CASE status WHEN 'pending' THEN 'queued' ELSE status END,
                   status, error_summary, created_at, updated_at, started_at, finished_at
            FROM ml_task
            """
        )
    if "knowledge_import" in tables:
        connection.exec_driver_sql(
            f"""
            INSERT INTO job (id, domain, kind, reference, status, phase,
                             error_summary, created_at, updated_at)
            SELECT id, 'knowledge', 'import', id, {_KNOWLEDGE_JOB_STATUS_CASE},
                   phase, error_summary, created_at, updated_at
            FROM knowledge_import
            """
        )
    if "knowledge_derivation" in tables:
        connection.exec_driver_sql(
            f"""
            INSERT INTO job (id, domain, kind, reference, status, phase,
                             error_summary, created_at, updated_at)
            SELECT id, 'knowledge', 'content_preparation', id, {_KNOWLEDGE_JOB_STATUS_CASE},
                   phase, error_summary, created_at, updated_at
            FROM knowledge_derivation
            """
        )
    if "knowledge_index_task" in tables:
        connection.exec_driver_sql(
            f"""
            INSERT INTO job (id, domain, kind, reference, status, phase,
                             error_summary, created_at, updated_at)
            SELECT id, 'knowledge', 'index_build', id, {_KNOWLEDGE_JOB_STATUS_CASE},
                   phase, error_summary, created_at, updated_at
            FROM knowledge_index_task
            """
        )
