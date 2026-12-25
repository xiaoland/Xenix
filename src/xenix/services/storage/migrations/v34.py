"""Keep the context occupancy a model response reported with the Messages it wrote."""

from sqlalchemy.engine import Engine


def migrate_v33_to_v34(engine: Engine) -> int:
    with engine.begin() as connection:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        connection.exec_driver_sql("ALTER TABLE conversation_message ADD COLUMN context_tokens INTEGER")
        connection.exec_driver_sql("PRAGMA user_version=34")
    return 34
