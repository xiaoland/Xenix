"""Attach newly created conversations to explicit user workspaces."""

from sqlalchemy.engine import Engine


def migrate_v29_to_v30(engine: Engine) -> int:
    with engine.begin() as connection:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        connection.exec_driver_sql("ALTER TABLE project ADD COLUMN is_workspace BOOLEAN NOT NULL DEFAULT 0")
        connection.exec_driver_sql(
            "ALTER TABLE conversation_thread ADD COLUMN project_id INTEGER REFERENCES project(id)"
        )
        connection.exec_driver_sql("CREATE INDEX ix_conversation_thread_project_id ON conversation_thread (project_id)")
        connection.exec_driver_sql("PRAGMA user_version=30")
    return 30
