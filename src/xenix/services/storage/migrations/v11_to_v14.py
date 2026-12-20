from __future__ import annotations

import json
from uuid import uuid4

from sqlalchemy.engine import Connection, Engine

from .. import models


def _create_provider_history(connection: Connection) -> None:
    connection.exec_driver_sql(
        """
        CREATE TABLE IF NOT EXISTS agent_provider_request (
            id VARCHAR NOT NULL PRIMARY KEY,
            thread_id VARCHAR NOT NULL,
            turn_id VARCHAR NOT NULL,
            run_id VARCHAR,
            provider_name VARCHAR,
            model VARCHAR,
            request_kind VARCHAR NOT NULL,
            status VARCHAR NOT NULL,
            input_message_ids JSON NOT NULL,
            output_message_ids JSON NOT NULL,
            usage_payload JSON,
            created_at DATETIME NOT NULL,
            completed_at DATETIME,
            FOREIGN KEY(thread_id) REFERENCES agent_thread (id),
            FOREIGN KEY(turn_id) REFERENCES agent_turn (id),
            FOREIGN KEY(run_id) REFERENCES agent_run (id)
        )
        """
    )
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_agent_provider_request_thread_id ON agent_provider_request (thread_id)"
    )
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_agent_provider_request_turn_id ON agent_provider_request (turn_id)"
    )
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_agent_provider_request_run_id ON agent_provider_request (run_id)"
    )
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_agent_provider_request_provider_name ON agent_provider_request (provider_name)"
    )
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_agent_provider_request_model ON agent_provider_request (model)"
    )
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_agent_provider_request_request_kind ON agent_provider_request (request_kind)"
    )
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_agent_provider_request_status ON agent_provider_request (status)"
    )


def _backfill_provider_history(connection: Connection) -> None:
    thread_rows = connection.exec_driver_sql(
        """
        SELECT id, system_prompt, created_at
        FROM agent_thread
        """
    ).all()
    for thread_row in thread_rows:
        thread_id = str(thread_row[0])
        has_system_message = connection.exec_driver_sql(
            """
            SELECT 1
            FROM agent_message
            WHERE thread_id=? AND kind IN ('SYSTEM', 'system')
            LIMIT 1
            """,
            (thread_id,),
        ).first()
        if has_system_message is not None:
            continue
        first_turn = connection.exec_driver_sql(
            """
            SELECT id, created_at
            FROM agent_turn
            WHERE thread_id=?
            ORDER BY sequence_index
            LIMIT 1
            """,
            (thread_id,),
        ).first()
        if first_turn is None:
            continue
        timestamp = first_turn[1] or thread_row[2]
        system_prompt = str(thread_row[1] or models.DEFAULT_AGENT_THREAD_SYSTEM_PROMPT)
        connection.exec_driver_sql(
            "UPDATE agent_message SET sequence_index=sequence_index + 1 WHERE thread_id=?",
            (thread_id,),
        )
        connection.exec_driver_sql(
            """
            INSERT INTO agent_message (
                id,
                thread_id,
                turn_id,
                sequence_index,
                kind,
                ui_author,
                content_blocks,
                provider_payload,
                status,
                created_at,
                updated_at,
                finalized_at
            )
            VALUES (?, ?, ?, 0, 'SYSTEM', 'SYSTEM', ?, '{}', 'completed', ?, ?, ?)
            """,
            (
                uuid4().hex,
                thread_id,
                first_turn[0],
                json.dumps([{"type": "text", "text": system_prompt}]),
                timestamp,
                timestamp,
                timestamp,
            ),
        )


def migrate_v10_to_v11(engine: Engine) -> int:
    with engine.begin() as connection:
        _create_provider_history(connection)
        table_names = {
            str(row[0]) for row in connection.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'").all()
        }
        if {"agent_thread", "agent_turn", "agent_message"}.issubset(table_names):
            _backfill_provider_history(connection)
        connection.exec_driver_sql("PRAGMA user_version=11")
    return 11


def migrate_v11_to_v12(engine: Engine) -> int:
    with engine.begin() as connection:
        table_names = {
            str(row[0]) for row in connection.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'").all()
        }
        if "agent_message" in table_names:
            kind_pairs = {
                "system": "SYSTEM",
                "user": "USER",
                "assistant": "ASSISTANT",
                "tool_call": "TOOL_CALL",
                "tool_call_result": "TOOL_CALL_RESULT",
            }
            for old_value, new_value in kind_pairs.items():
                connection.exec_driver_sql(
                    "UPDATE agent_message SET kind=? WHERE kind=?",
                    (new_value, old_value),
                )

            author_pairs = {
                "system": "SYSTEM",
                "user": "USER",
                "assistant": "ASSISTANT",
                "tool": "TOOL",
            }
            for old_value, new_value in author_pairs.items():
                connection.exec_driver_sql(
                    "UPDATE agent_message SET ui_author=? WHERE ui_author=?",
                    (new_value, old_value),
                )

        connection.exec_driver_sql("PRAGMA user_version=12")
    return 12


def migrate_v12_to_v13(engine: Engine) -> int:
    with engine.begin() as connection:
        table_names = {
            str(row[0]) for row in connection.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'").all()
        }
        if "agent_thread" in table_names:
            thread_columns = {
                str(row[1]) for row in connection.exec_driver_sql("PRAGMA table_info(agent_thread)").all()
            }
            if "selected_fq_model_key" not in thread_columns:
                connection.exec_driver_sql("ALTER TABLE agent_thread ADD COLUMN selected_fq_model_key VARCHAR")
            connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_agent_thread_selected_fq_model_key "
                "ON agent_thread (selected_fq_model_key)"
            )
        connection.exec_driver_sql("PRAGMA user_version=13")
    return 13


def migrate_v13_to_v14(engine: Engine) -> int:
    with engine.begin() as connection:
        connection.exec_driver_sql(
            """
            CREATE TABLE IF NOT EXISTS dataset_import (
                id VARCHAR NOT NULL PRIMARY KEY,
                project_id VARCHAR NOT NULL,
                original_path VARCHAR NOT NULL,
                original_file_name VARCHAR NOT NULL,
                source_format VARCHAR NOT NULL,
                status VARCHAR NOT NULL,
                created_at DATETIME NOT NULL,
                FOREIGN KEY(project_id) REFERENCES project (id)
            )
            """
        )
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_dataset_import_project_id ON dataset_import (project_id)"
        )
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_dataset_import_source_format ON dataset_import (source_format)"
        )
        connection.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_dataset_import_status ON dataset_import (status)")

        connection.exec_driver_sql(
            """
            CREATE TABLE IF NOT EXISTS dataset_workbook (
                id VARCHAR NOT NULL PRIMARY KEY,
                import_id VARCHAR NOT NULL,
                sheet_count INTEGER NOT NULL,
                engine VARCHAR,
                metadata_payload JSON NOT NULL,
                created_at DATETIME NOT NULL,
                FOREIGN KEY(import_id) REFERENCES dataset_import (id)
            )
            """
        )
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_dataset_workbook_import_id ON dataset_workbook (import_id)"
        )

        table_names = {
            str(row[0]) for row in connection.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'").all()
        }
        if "dataset" in table_names:
            dataset_columns = {str(row[1]) for row in connection.exec_driver_sql("PRAGMA table_info(dataset)").all()}
            new_columns = {
                "import_id": "VARCHAR",
                "workbook_id": "VARCHAR",
                "sheet_name": "VARCHAR",
                "sheet_index": "INTEGER",
            }
            for column_name, column_type in new_columns.items():
                if column_name not in dataset_columns:
                    connection.exec_driver_sql(f"ALTER TABLE dataset ADD COLUMN {column_name} {column_type}")
            for column_name in new_columns:
                connection.exec_driver_sql(
                    f"CREATE INDEX IF NOT EXISTS ix_dataset_{column_name} ON dataset ({column_name})"
                )
        connection.exec_driver_sql("PRAGMA user_version=14")
    return 14
