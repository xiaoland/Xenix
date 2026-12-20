import os
from pathlib import Path

import pytest
from sqlmodel import Session, select

from xenix.config import ensure_app_dirs, get_app_paths
from xenix.services.artifact_service import ArtifactService
from xenix.services.knowledge_import_service import ImportExecution, KnowledgeImportService
from xenix.services.knowledge_import_worker import InlineKnowledgeImportWorkerRunner, read_worker_result
from xenix.services.storage import StorageBootstrapService
from xenix.services.storage.layout import (
    knowledge_import_result_path,
    knowledge_root,
)
from xenix.services.storage.models import KnowledgeCanonicalGenerationRow
from xenix.services.storage.repositories import KnowledgeRepository


def test_parent_publishes_typed_worker_output_from_private_staging(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("XENIX_APP_HOME", str(tmp_path / "xenix-home"))
    paths = ensure_app_dirs(get_app_paths())
    storage = StorageBootstrapService().initialize(paths)
    source = tmp_path / "rules.txt"
    source.write_text("雨具目标库存采用三周平均销量。", encoding="utf-8")
    importer = KnowledgeImportService(
        paths=paths,
        session_factory=storage.session_factory,
        artifact_service=ArtifactService(storage.session_factory),
        knowledge_repository=KnowledgeRepository(),
    )

    try:
        imported = importer.import_file(source, timeout=30)
        worker_result = read_worker_result(
            knowledge_import_result_path(paths, imported.import_id)
        )

        assert worker_result.worker_pid != os.getpid()
        assert worker_result.staged_relative_path == (
            f"tasks/imports/{imported.import_id}/canonical"
        )
        assert not (
            knowledge_root(paths) / worker_result.staged_relative_path
        ).exists()
        with Session(storage.engine) as session:
            generation = session.exec(
                select(KnowledgeCanonicalGenerationRow).where(
                    KnowledgeCanonicalGenerationRow.id
                    == imported.canonical_generation_id
                )
            ).one()
        assert generation.relative_path.startswith("objects/canonical/")
        assert (knowledge_root(paths) / generation.relative_path).is_dir()
        importer.run_unit(imported.import_id)
        assert importer.job_outcome(imported.import_id) == ("canonical_ready", None)
    finally:
        importer.shutdown()
        storage.engine.dispose()


def test_standalone_import_processes_next_file_after_failure_cannot_be_recorded(
    app_paths, storage, tmp_path, monkeypatch, caplog,
) -> None:
    repository = KnowledgeRepository()
    get_import = repository.get_import

    def unavailable_for_first_file(session, import_id):
        row = get_import(session, import_id)
        if row is not None and row.original_file_name == "first.txt":
            raise RuntimeError("import storage unavailable")
        return row

    monkeypatch.setattr(repository, "get_import", unavailable_for_first_file)
    importer = KnowledgeImportService(
        paths=app_paths,
        session_factory=storage.session_factory,
        artifact_service=ArtifactService(storage.session_factory),
        knowledge_repository=repository,
        execution=ImportExecution(
            worker_runner=InlineKnowledgeImportWorkerRunner(app_paths),
        ),
    )
    try:
        first = tmp_path / "first.txt"
        first.write_text("first")
        broken = importer.enqueue_file(first)
        second = tmp_path / "second.txt"
        second.write_text("second")
        assert importer.import_file(second, timeout=15).canonical_ready
        assert f"could not finish attempt {broken.import_id}" in caplog.text
        with pytest.raises(RuntimeError, match="storage unavailable"):
            importer.run_unit(broken.import_id)
        with storage.session_factory() as session:
            assert get_import(session, broken.import_id).status == "queued"
    finally:
        importer.shutdown()
