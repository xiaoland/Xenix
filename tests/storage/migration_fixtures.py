"""Build historical SQLite states from frozen SQL before running current migrations."""

from __future__ import annotations

import sqlite3
from pathlib import Path


FIXTURE_TIMESTAMP = "2026-07-01T00:00:00+00:00"


def create_unsupported_database(db_path: Path, version: int) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as connection:
        connection.execute(f"PRAGMA user_version={version}")


def create_static_knowledge_database(db_path: Path, version: int) -> None:
    """Materialize historical SQL without importing current models or migrations."""

    if version not in {15, 16, 17, 18, 19, 20, 21}:
        raise ValueError(version)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as connection:
        connection.executescript(
            (Path(__file__).with_name("fixtures") / "v15-conversation-baseline.sql").read_text(encoding="utf-8")
        )
        connection.execute(
            "INSERT INTO conversation_thread VALUES (?, ?, ?, ?, ?, ?)",
            ("thread-1", "Historical", "You are Xenix.", None, FIXTURE_TIMESTAMP, FIXTURE_TIMESTAMP),
        )
        connection.execute(
            "INSERT INTO conversation_message "
            "(id, thread_id, sequence_index, kind, content_payload, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("message-1", "thread-1", 0, "user", '{"text":"kept"}', FIXTURE_TIMESTAMP),
        )
        connection.execute(
            "INSERT INTO artifact VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "artifact-1",
                "FILE",
                "规则.txt",
                "C:/xenix/artifacts/knowledge/source.txt",
                "text/plain",
                None,
                None,
                '{"source":"historical"}',
                1,
                FIXTURE_TIMESTAMP,
            ),
        )

        if version >= 16:
            _create_static_v16_knowledge_shape(connection)
        if version >= 17:
            connection.executescript(
                (Path(__file__).with_name("fixtures") / "v17-knowledge-index.sql").read_text(encoding="utf-8")
            )
            connection.execute(
                "UPDATE knowledge_document "
                "SET source_sha256=?, source_format='txt', canonical_path=? "
                "WHERE id='document-1'",
                ("A" * 64, "objects/legacy/canonical.json.zst"),
            )
        if version >= 18:
            connection.executescript(
                (Path(__file__).with_name("fixtures") / "v18-vector-generation.sql").read_text(encoding="utf-8")
            )
            connection.execute(
                "INSERT INTO knowledge_vector_generation VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "vector-generation-1",
                    "global",
                    "B" * 64,
                    "C" * 64,
                    "provider",
                    "embedding-model",
                    3,
                    "cosine",
                    "indexes/vector-generation-1",
                    1,
                    FIXTURE_TIMESTAMP,
                ),
            )
        if version >= 19:
            connection.executescript(
                (Path(__file__).with_name("fixtures") / "v19-retrieval-derivation.sql").read_text(encoding="utf-8")
            )
        if version >= 20:
            connection.execute(
                "UPDATE knowledge_import SET status='canonical_ready', phase='completed' "
                "WHERE status='succeeded'"
            )
            connection.execute(
                "CREATE UNIQUE INDEX uq_knowledge_import_planned_document_attempt "
                "ON knowledge_import (planned_document_id, attempt_number)"
            )
        if version >= 21:
            connection.executescript(
                (Path(__file__).with_name("fixtures") / "v21-index-task.sql").read_text(encoding="utf-8")
            )
        connection.execute(f"PRAGMA user_version={version}")


def _create_static_v16_knowledge_shape(connection: sqlite3.Connection) -> None:
    connection.executescript(
        (Path(__file__).with_name("fixtures") / "v16-knowledge-import.sql").read_text(encoding="utf-8")
    )
    connection.execute(
        "INSERT INTO knowledge_document VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "document-1",
            "global",
            "雨季规则",
            "artifact-1",
            "canonical-generation-1",
            1,
            FIXTURE_TIMESTAMP,
            FIXTURE_TIMESTAMP,
        ),
    )
    connection.execute(
        "INSERT INTO knowledge_unit VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "unit-1",
            "document-1",
            "canonical-generation-1",
            0,
            "雨具按三周需求备货。",
            "雨具 三周 需求 备货",
            '{"passage":1}',
            FIXTURE_TIMESTAMP,
        ),
    )
    connection.execute(
        "INSERT INTO knowledge_unit_fts VALUES (?, ?, ?)",
        ("unit-1", "雨季规则", "雨具 三周 需求 备货"),
    )
    connection.execute(
        "INSERT INTO knowledge_import VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "import-1",
            "global",
            "规则.txt",
            "txt",
            "A" * 64,
            "succeeded",
            "document-1",
            "artifact-1",
            "objects/legacy/canonical.json.zst",
            0,
            None,
            None,
            FIXTURE_TIMESTAMP,
            FIXTURE_TIMESTAMP,
        ),
    )


def sqlite_user_version(db_path: Path) -> int:
    with sqlite3.connect(db_path) as connection:
        return int(connection.execute("PRAGMA user_version").fetchone()[0])
