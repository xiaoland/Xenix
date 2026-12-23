"""Let people pin conversations and arrange the sidebar by hand."""

from sqlalchemy.engine import Engine


def migrate_v30_to_v31(engine: Engine) -> int:
    with engine.begin() as connection:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        connection.exec_driver_sql("ALTER TABLE conversation_thread ADD COLUMN pinned_at DATETIME")
        connection.exec_driver_sql("ALTER TABLE conversation_thread ADD COLUMN display_rank FLOAT")
        connection.exec_driver_sql("PRAGMA user_version=31")
    return 31
