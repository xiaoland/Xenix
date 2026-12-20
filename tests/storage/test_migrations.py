from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, create_engine, select

from xenix.config import ensure_app_dirs, get_app_paths
from xenix.exceptions import StorageBootstrapError
from xenix.services.storage import StorageBootstrapService
from xenix.services.storage.layout import database_path
from xenix.services.storage.migrations import (
    CURRENT_SCHEMA_VERSION,
    get_user_version,
    migrate_v23_to_v24,
    migrate_v24_to_v25,
    migrate_v25_to_v26,
    migrate_v26_to_v27,
    run_migrations,
)
from xenix.services.storage.identity import reserve_ids
from xenix.services.storage.models import (
    ArtifactKind,
    ArtifactRow,
    ConversationThreadRow,
    DatasetColumnBindingRow,
    JobDomain,
    JobRow,
    JobStatus,
    KnowledgeCanonicalGenerationRow,
    KnowledgeDerivationRow,
    KnowledgeDocumentRow,
    KnowledgeImportRow,
    KnowledgeUnitRow,
    KnowledgeVectorGenerationRow,
    ProjectRow,
)
from xenix.services.storage.repositories.knowledge import KnowledgeRepository
from xenix.services.storage.knowledge_projection import (
    RETRIEVAL_PROJECTION_VERSION,
    retrieval_content_fingerprint,
)

_NOW = "2026-07-01T00:00:00+00:00"


def test_v23_to_v24_adds_nullable_dataset_snapshot_without_inventing_history(
    tmp_path: Path,
) -> None:
    database = tmp_path / "v23.db"
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            """
            CREATE TABLE dataset_column_binding (
                id VARCHAR NOT NULL PRIMARY KEY,
                dataset_id VARCHAR NOT NULL,
                role_bindings JSON NOT NULL,
                model_key VARCHAR,
                model_family VARCHAR,
                model_task_kind VARCHAR,
                schema_version INTEGER NOT NULL,
                created_at DATETIME NOT NULL
            )
            """
        )
        connection.exec_driver_sql(
            "INSERT INTO dataset_column_binding VALUES "
            "('binding-legacy', 'dataset-1', '[]', NULL, NULL, NULL, 1, ?)",
            (_NOW,),
        )
        connection.exec_driver_sql("PRAGMA user_version=23")

    assert migrate_v23_to_v24(engine) == 24
    assert get_user_version(engine) == 24
    with engine.connect() as connection:
        columns = {
            str(row[1])
            for row in connection.exec_driver_sql(
                "PRAGMA table_info(dataset_column_binding)"
            ).all()
        }
    assert "dataset_snapshot_payload" in columns
    with Session(engine) as session:
        binding = session.get(DatasetColumnBindingRow, "binding-legacy")
        assert binding is not None
        assert binding.schema_version == 1
        assert binding.dataset_snapshot_payload is None


def test_v24_to_v25_adds_nullable_public_artifact_reference(tmp_path: Path) -> None:
    database = tmp_path / "v24.db"
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            """
            CREATE TABLE artifact (
                id VARCHAR NOT NULL PRIMARY KEY
            )
            """
        )
        connection.exec_driver_sql(
            """
            CREATE TABLE ml_task_artifact (
                id VARCHAR NOT NULL PRIMARY KEY,
                ml_task_id VARCHAR NOT NULL,
                artifact_kind VARCHAR NOT NULL,
                absolute_path VARCHAR NOT NULL,
                ready_to_open BOOLEAN NOT NULL,
                created_at DATETIME NOT NULL
            )
            """
        )
        connection.exec_driver_sql(
            "INSERT INTO ml_task_artifact VALUES "
            "('task-artifact-1', 'task-1', 'evaluation_report', 'C:/report.json', 1, ?)",
            (_NOW,),
        )
        connection.exec_driver_sql("PRAGMA user_version=24")

    assert migrate_v24_to_v25(engine) == 25
    assert get_user_version(engine) == 25
    with engine.connect() as connection:
        columns = {
            str(row[1])
            for row in connection.exec_driver_sql(
                "PRAGMA table_info(ml_task_artifact)"
            ).all()
        }
        foreign_keys = connection.exec_driver_sql(
            "PRAGMA foreign_key_list(ml_task_artifact)"
        ).all()
        legacy_artifact_id = connection.exec_driver_sql(
            "SELECT artifact_id FROM ml_task_artifact WHERE id='task-artifact-1'"
        ).scalar_one()
    assert "artifact_id" in columns
    assert any(row[2] == "artifact" and row[3] == "artifact_id" for row in foreign_keys)
    assert legacy_artifact_id is None


def test_v25_to_v26_adds_dataset_derivation_tables(tmp_path: Path) -> None:
    database = tmp_path / "v25.db"
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    with engine.begin() as connection:
        connection.exec_driver_sql("PRAGMA user_version=25")

    assert migrate_v25_to_v26(engine) == 26
    assert get_user_version(engine) == 26
    inspector = inspect(engine)
    assert {"dataset_derivation", "dataset_derivation_input"}.issubset(
        inspector.get_table_names()
    )
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO dataset_derivation VALUES (?, ?, ?, ?, ?, ?)",
            (
                "dataset-output",
                "data.transform",
                '{"sql":"SELECT 1"}',
                "keep valid rows",
                "tool-call-1",
                _NOW,
            ),
        )
        connection.exec_driver_sql(
            "INSERT INTO dataset_derivation_input VALUES (?, ?, ?, ?, ?)",
            ("edge-1", "dataset-output", "dataset-input", 0, "input"),
        )
    # This edge produces v26, not today's ORM contract. Current ORM readability
    # is proved by the composed upgrade tests below.
    with engine.connect() as connection:
        derivation = connection.exec_driver_sql(
            "SELECT parameters_payload, tool_call_message_id FROM dataset_derivation"
        ).one()
        assert derivation == ('{"sql":"SELECT 1"}', "tool-call-1")
        assert connection.exec_driver_sql("SELECT input_position FROM dataset_derivation_input").scalar_one() == 0


def test_v26_to_v27_adds_job_table_and_backfills_domain_authorities(tmp_path: Path) -> None:
    database = tmp_path / "v26.db"
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            """
            CREATE TABLE ml_task (
                id VARCHAR NOT NULL PRIMARY KEY,
                task_type VARCHAR NOT NULL,
                status VARCHAR NOT NULL,
                error_summary VARCHAR,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                started_at DATETIME,
                finished_at DATETIME
            )
            """
        )
        for table in ("knowledge_import", "knowledge_derivation", "knowledge_index_task"):
            connection.exec_driver_sql(
                f"""
                CREATE TABLE {table} (
                    id VARCHAR NOT NULL PRIMARY KEY,
                    status VARCHAR NOT NULL,
                    phase VARCHAR NOT NULL,
                    error_summary VARCHAR,
                    created_at DATETIME NOT NULL,
                    updated_at DATETIME NOT NULL
                )
                """
            )
        connection.exec_driver_sql(
            "INSERT INTO ml_task (id, task_type, status, created_at, updated_at) "
            "VALUES ('ml-pending', 'fit', 'pending', ?, ?), "
            "('ml-running', 'apply', 'running', ?, ?), "
            "('ml-done', 'evaluate', 'succeeded', ?, ?), "
            "('ml-failed', 'fit', 'failed', ?, ?)",
            (_NOW, _NOW, _NOW, _NOW, _NOW, _NOW, _NOW, _NOW),
        )
        connection.exec_driver_sql(
            "INSERT INTO knowledge_import (id, status, phase, created_at, updated_at) "
            "VALUES ('imp-pending', 'pending', 'queued', ?, ?), "
            "('imp-ready', 'canonical_ready', 'completed', ?, ?), "
            "('imp-reused', 'reused', 'completed', ?, ?), "
            "('imp-attention', 'needs_attention', 'parsing', ?, ?), "
            "('imp-cancelled', 'cancelled', 'parsing', ?, ?)",
            (_NOW, _NOW, _NOW, _NOW, _NOW, _NOW, _NOW, _NOW, _NOW, _NOW),
        )
        connection.exec_driver_sql(
            "INSERT INTO knowledge_derivation (id, status, phase, created_at, updated_at) "
            "VALUES ('der-queued', 'queued', 'queued', ?, ?), "
            "('der-ready', 'retrieval_ready', 'completed', ?, ?)",
            (_NOW, _NOW, _NOW, _NOW),
        )
        connection.exec_driver_sql(
            "INSERT INTO knowledge_index_task (id, status, phase, created_at, updated_at) "
            "VALUES ('idx-queued', 'queued', 'queued', ?, ?), "
            "('idx-failed', 'failed', 'indexing', ?, ?)",
            (_NOW, _NOW, _NOW, _NOW),
        )
        connection.exec_driver_sql("PRAGMA user_version=26")

    assert migrate_v26_to_v27(engine) == 27
    assert get_user_version(engine) == 27
    inspector = inspect(engine)
    assert "job" in inspector.get_table_names()
    assert {"uq_job_domain_reference"}.issubset(
        {constraint["name"] for constraint in inspector.get_unique_constraints("job")}
    )

    with Session(engine) as session:
        jobs = {job.reference: job for job in session.exec(select(JobRow))}
        assert len(jobs) == 13
        assert jobs["ml-pending"].domain is JobDomain.ML
        assert jobs["ml-pending"].status is JobStatus.QUEUED
        assert jobs["ml-pending"].kind == "fit"
        assert jobs["ml-done"].status is JobStatus.SUCCEEDED
        assert jobs["ml-failed"].status is JobStatus.FAILED
        assert jobs["imp-pending"].domain is JobDomain.KNOWLEDGE
        assert jobs["imp-pending"].kind == "import"
        assert jobs["imp-pending"].status is JobStatus.QUEUED
        assert jobs["imp-ready"].status is JobStatus.SUCCEEDED
        assert jobs["imp-reused"].status is JobStatus.SUCCEEDED
        assert jobs["imp-attention"].status is JobStatus.FAILED
        assert jobs["imp-cancelled"].status is JobStatus.CANCELLED
        assert jobs["der-queued"].kind == "content_preparation"
        assert jobs["der-ready"].status is JobStatus.SUCCEEDED
        assert jobs["idx-queued"].kind == "index_build"
        assert jobs["idx-failed"].status is JobStatus.FAILED


def _create_unsupported_database(db_path: Path, version: int) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as connection:
        connection.execute(f"PRAGMA user_version={version}")


def _create_static_knowledge_database(db_path: Path, version: int) -> None:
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
            ("thread-1", "Historical", "You are Xenix.", None, _NOW, _NOW),
        )
        connection.execute(
            "INSERT INTO conversation_message "
            "(id, thread_id, sequence_index, kind, content_payload, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("message-1", "thread-1", 0, "user", '{"text":"kept"}', _NOW),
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
                _NOW,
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
                    _NOW,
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
            _NOW,
            _NOW,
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
            _NOW,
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
            _NOW,
            _NOW,
        ),
    )


def _sqlite_user_version(db_path: Path) -> int:
    with sqlite3.connect(db_path) as connection:
        return int(connection.execute("PRAGMA user_version").fetchone()[0])


def _publish_current_retrieval(
    session,
    repository: KnowledgeRepository,
    document: KnowledgeDocumentRow,
    *,
    import_id: str,
    unit_id: str,
) -> tuple[KnowledgeDerivationRow, KnowledgeDerivationRow]:
    first = repository.create_derivation(
        session,
        KnowledgeDerivationRow(
            document_id=document.id,
            canonical_generation_id=document.canonical_generation_id,
            import_id=import_id,
            status="failed",
            phase="derive_units",
            attempt_number=1,
            retryable=True,
        ),
    )
    retry = repository.create_derivation(
        session,
        KnowledgeDerivationRow(
            document_id=document.id,
            canonical_generation_id=document.canonical_generation_id,
            import_id=import_id,
            status="succeeded",
            phase="publish",
            attempt_number=2,
            retry_of=first.id,
        ),
    )
    repository.replace_units(
        session,
        document=document,
        units=[
            KnowledgeUnitRow(
                id=unit_id,
                document_id=document.id,
                canonical_generation_id=document.canonical_generation_id,
                ordinal=0,
                text="当前雨具规则",
                search_text="当前 雨具 规则",
                locator_payload={"passage": 1},
            )
        ],
    )
    document.retrieval_projection_version = RETRIEVAL_PROJECTION_VERSION
    document.retrieval_content_fingerprint = retrieval_content_fingerprint(
        [(0, "当前雨具规则", {"passage": 1})]
    )
    document.retrieval_unit_count = 1
    session.add(document)
    return first, retry


def _assert_current_round_trip(context, *, suffix: str) -> None:
    repository = KnowledgeRepository()
    document_id, import_id, generation_id, unit_id = reserve_ids(context.session_factory, 4)
    with context.session_factory() as session:
        artifact_id = session.exec(select(ArtifactRow.id)).first()
        document = repository.create_document(
            session,
            KnowledgeDocumentRow(
                id=document_id,
                title="当前规则",
                source_artifact_id=artifact_id,
                source_sha256=(suffix * 64)[:64],
                source_format="txt",
                canonical_generation_id=generation_id,
                retrieval_generation_id=generation_id,
                retrieval_status="ready",
            ),
        )
        import_row = repository.create_import(
            session,
            KnowledgeImportRow(
                id=import_id,
                original_file_name="current.txt",
                source_format="txt",
                source_sha256=document.source_sha256,
                status="canonical_ready",
                phase="publish",
                planned_document_id=document_id,
                document_id=document_id,
                source_artifact_id=artifact_id,
                canonical_generation_id=generation_id,
                envelope_sha256="d" * 64,
                content_ir_sha256="e" * 64,
            ),
        )
        canonical = repository.create_canonical_generation(
            session,
            KnowledgeCanonicalGenerationRow(
                id=generation_id,
                document_id=document_id,
                import_id=import_row.id,
                source_artifact_id=artifact_id,
                library_id="global",
                source_sha256=document.source_sha256 or "",
                source_format="txt",
                media_type="text/plain",
                display_name="current.txt",
                envelope_sha256="d" * 64,
                content_ir_sha256="e" * 64,
                relative_path=f"objects/canonical/{suffix}",
                schema_version=2,
                pipeline_payload={"parser": "docling"},
                warnings_payload=["legacy_safe"],
            ),
        )
        first, retry = _publish_current_retrieval(
            session, repository, document, import_id=import_id, unit_id=unit_id
        )
        session.commit()
        session.expire_all()

        loaded = repository.get_canonical_generation(session, canonical.id)
        assert loaded is not None
        assert loaded.pipeline_payload == {"parser": "docling"}
        assert loaded.warnings_payload == ["legacy_safe"]
        assert repository.get_derivation(session, retry.id).retry_of == first.id  # type: ignore[union-attr]
        assert [row.id for row in repository.list_current_units(session, library_id="global") if row.document_id == document_id] == [unit_id]
        assert repository.search_unit_ids(
            session,
            fts_query='"当前"',
            library_id="global",
            document_ids=[document_id],
            limit=5,
        ) == [unit_id]
        assert session.exec(text("PRAGMA foreign_key_check")).all() == []

        with pytest.raises(IntegrityError):
            repository.create_import(
                session,
                KnowledgeImportRow(
                        original_file_name="duplicate.txt",
                    source_format="txt",
                    planned_document_id=document_id,
                    attempt_number=1,
                ),
            )
        session.rollback()


def test_storage_bootstrap_rejects_unknown_schema_version(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XENIX_APP_HOME", str(tmp_path / "xenix-home"))
    paths = ensure_app_dirs(get_app_paths())
    _create_unsupported_database(database_path(paths), 99)

    with pytest.raises(StorageBootstrapError):
        StorageBootstrapService().initialize(paths)


def test_fresh_v23_schema_is_orm_fts_fk_and_unique_readable(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("XENIX_APP_HOME", str(tmp_path / "xenix-home"))
    paths = ensure_app_dirs(get_app_paths())

    context = StorageBootstrapService().initialize(paths)

    assert get_user_version(context.engine) == CURRENT_SCHEMA_VERSION
    assert {
        "knowledge_canonical_generation",
        "knowledge_derivation",
        "knowledge_index_task",
    }.issubset(inspect(context.engine).get_table_names())
    with context.session_factory() as session:
        session.add(
            ArtifactRow(
                kind=ArtifactKind.FILE,
                title="source.txt",
                absolute_path="C:/xenix/artifacts/knowledge/source.txt",
            )
        )
        session.commit()
    _assert_current_round_trip(context, suffix="f")


def test_static_supported_fixture_upgrades_with_orm_fts_and_fk_proof(
    monkeypatch,
    tmp_path: Path,
) -> None:
    version = 21
    monkeypatch.setenv("XENIX_APP_HOME", str(tmp_path / f"xenix-home-{version}"))
    paths = ensure_app_dirs(get_app_paths())
    _create_static_knowledge_database(database_path(paths), version)

    context = StorageBootstrapService().initialize(paths)

    assert get_user_version(context.engine) == CURRENT_SCHEMA_VERSION
    with context.session_factory() as session:
        artifact = session.exec(select(ArtifactRow)).one()
        assert artifact is not None and artifact.kind is ArtifactKind.FILE
        assert session.exec(text("PRAGMA foreign_key_check")).all() == []
        if version >= 16:
            document = session.exec(select(KnowledgeDocumentRow)).one()
            unit = session.exec(select(KnowledgeUnitRow)).one()
            import_row = session.exec(select(KnowledgeImportRow)).one()
            assert document is not None
            assert document.retrieval_generation_id is None
            assert document.retrieval_status == "pending"
            assert document.retrieval_projection_version is None
            assert document.retrieval_content_fingerprint is None
            assert document.retrieval_unit_count == 0
            assert unit is not None and unit.locator_payload == {"passage": 1}
            assert import_row is not None
            assert import_row.status == "canonical_ready"
            assert import_row.phase == "completed"
            assert import_row.attempt_number == 1
            assert import_row.planned_document_id == document.id
            assert import_row.canonical_generation_id == document.canonical_generation_id
            assert import_row.canonical_path == "objects/legacy/canonical.json.zst"
            assert session.get(KnowledgeCanonicalGenerationRow, document.canonical_generation_id) is None
        if version in {18, 19, 20, 21}:
            vector = session.exec(select(KnowledgeVectorGenerationRow)).one()
            assert vector is not None and vector.dimensions == 3
            assert vector.corpus_fingerprint_schema == 0
    _assert_current_round_trip(context, suffix=str(version)[-1])


def test_v20_migration_deterministically_repairs_duplicate_import_attempt_numbers(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("XENIX_APP_HOME", str(tmp_path / "xenix-home-duplicate-attempts"))
    paths = ensure_app_dirs(get_app_paths())
    path = database_path(paths)
    _create_static_knowledge_database(path, 19)
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            INSERT INTO knowledge_import (
                id, library_id, original_file_name, source_format, source_sha256,
                status, document_id, source_artifact_id, canonical_path,
                reused_existing, error_code, error_summary, created_at, updated_at,
                phase, attempt_number, retry_of, planned_document_id,
                canonical_generation_id, envelope_sha256, content_ir_sha256,
                retryable, cancel_requested
            )
            SELECT
                'import-duplicate', library_id, 'duplicate.txt', source_format,
                source_sha256, status, document_id, source_artifact_id,
                canonical_path, 1, error_code, error_summary, created_at, updated_at,
                phase, 1, 'import-1', planned_document_id,
                canonical_generation_id, envelope_sha256, content_ir_sha256,
                retryable, cancel_requested
            FROM knowledge_import WHERE id='import-1'
            """
        )

    context = StorageBootstrapService().initialize(paths)

    with context.session_factory() as session:
        rows = list(
            session.exec(
                select(KnowledgeImportRow)

                .order_by(KnowledgeImportRow.attempt_number)
            )
        )
        assert [row.attempt_number for row in rows] == [1, 2]
        assert rows[1].retry_of == rows[0].id
        assert rows[1].planned_document_id == rows[0].planned_document_id


def test_supported_version_with_incomplete_source_shape_is_preserved(
    monkeypatch,
    tmp_path: Path,
) -> None:
    version = 20
    table_to_remove = "knowledge_derivation"
    monkeypatch.setenv("XENIX_APP_HOME", str(tmp_path / f"xenix-home-{version}"))
    paths = ensure_app_dirs(get_app_paths())
    db_path = database_path(paths)
    _create_static_knowledge_database(db_path, version)
    with sqlite3.connect(db_path) as connection:
        connection.execute(f"DROP TABLE {table_to_remove}")

    with pytest.raises(StorageBootstrapError):
        StorageBootstrapService().initialize(paths)

    assert _sqlite_user_version(db_path) == version


def test_v30_preserves_old_projects_and_keeps_existing_threads_independent(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'v29.db'}")
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "CREATE TABLE project (id INTEGER PRIMARY KEY, name VARCHAR NOT NULL, "
                "description VARCHAR, created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)"
            )
            connection.exec_driver_sql(
                "CREATE TABLE conversation_thread (id INTEGER PRIMARY KEY, title VARCHAR, "
                "system_prompt VARCHAR NOT NULL, selected_fq_model_key VARCHAR, "
                "created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)"
            )
            connection.exec_driver_sql(
                "INSERT INTO project VALUES (21, 'Agent Analysis', NULL, ?, ?)", (_NOW, _NOW),
            )
            connection.exec_driver_sql(
                "INSERT INTO conversation_thread VALUES (42, 'History', 'Prompt', NULL, ?, ?)", (_NOW, _NOW),
            )
            connection.exec_driver_sql("PRAGMA user_version=29")

        assert run_migrations(engine) == CURRENT_SCHEMA_VERSION
        assert run_migrations(engine) == CURRENT_SCHEMA_VERSION
        with Session(engine) as session:
            previous_project = session.get(ProjectRow, 21)
            previous_thread = session.get(ConversationThreadRow, 42)
            assert previous_project is not None
            assert previous_project.name == "Agent Analysis" and not previous_project.is_workspace
            assert previous_thread is not None
            assert previous_thread.title == "History" and previous_thread.project_id is None
        assert inspect(engine).get_foreign_keys("conversation_thread")[0]["referred_table"] == "project"
    finally:
        engine.dispose()
