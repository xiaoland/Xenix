"""Persist the sidebar's unread and failed-turn marks; existing conversations start as read."""

from sqlalchemy.engine import Engine


def migrate_v31_to_v32(engine: Engine) -> int:
    with engine.begin() as connection:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        connection.exec_driver_sql("ALTER TABLE conversation_thread ADD COLUMN unread BOOLEAN NOT NULL DEFAULT 0")
        connection.exec_driver_sql(
            "ALTER TABLE conversation_thread ADD COLUMN last_turn_failed BOOLEAN NOT NULL DEFAULT 0"
        )
        connection.exec_driver_sql("PRAGMA user_version=32")
    return 32
