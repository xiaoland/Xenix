"""Persist conversation summaries that stand in for older messages in provider requests."""

from sqlalchemy.engine import Engine


def migrate_v32_to_v33(engine: Engine) -> int:
    with engine.begin() as connection:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        connection.exec_driver_sql(
            "CREATE TABLE conversation_compaction ("
            "id INTEGER NOT NULL PRIMARY KEY, "
            "thread_id INTEGER NOT NULL REFERENCES conversation_thread(id), "
            "first_kept_message_id INTEGER NOT NULL REFERENCES conversation_message(id) ON DELETE CASCADE, "
            "marker_message_id INTEGER NOT NULL REFERENCES conversation_message(id) ON DELETE CASCADE, "
            "summary VARCHAR NOT NULL, created_at DATETIME NOT NULL)"
        )
        connection.exec_driver_sql(
            "CREATE INDEX ix_conversation_compaction_thread_id ON conversation_compaction (thread_id)"
        )
        connection.exec_driver_sql("PRAGMA user_version=33")
    return 33
