from threading import Event
from unittest.mock import Mock

import pytest
from sqlmodel import select

from xenix.exceptions import ValidationError
from xenix.services.artifact_service import ArtifactService
from xenix.services.job_scheduler import JobScheduler
from xenix.services.knowledge_derivation_service import KnowledgeDerivationService
from xenix.services.knowledge_import_service import ImportExecution, ImportCompletion, KnowledgeImportService
from xenix.services.knowledge_import_worker import InlineKnowledgeImportWorkerRunner
from xenix.services.knowledge_index_service import KnowledgeIndexService
from xenix.services.knowledge_job_handlers import KnowledgeDerivationHandler, KnowledgeImportHandler
from xenix.services.knowledge_service import KnowledgeService
from xenix.services.knowledge_task_query import KnowledgeTaskQueryService
from xenix.services.knowledge_workspace_service import KnowledgeTaskActions
from xenix.services.storage.identity import reserve_ids
from xenix.services.storage.models import JobRow, JobStatus, KnowledgeDerivationRow
from xenix.services.storage.repositories import KnowledgeRepository


@pytest.fixture
def import_document(app_paths, storage, tmp_path):
    importer = KnowledgeImportService(
        paths=app_paths,
        session_factory=storage.session_factory,
        artifact_service=ArtifactService(storage.session_factory),
        knowledge_repository=KnowledgeRepository(),
        execution=ImportExecution(
            worker_runner=InlineKnowledgeImportWorkerRunner(app_paths),
            start_worker=False,
        ),
    )

    def submit(name):
        source = tmp_path / f"{name}.txt"
        source.write_text(f"The inventory policy for {name}.", encoding="utf-8")
        receipt = importer.enqueue_file(source)
        importer.run_unit(receipt.import_id)
        return importer.wait_for_import(receipt.import_id)

    try:
        yield submit
    finally:
        importer.shutdown()


def test_queued_import_without_automatic_ocr_cancels_both_records(app_paths, storage, tmp_path):
    scheduler = JobScheduler(storage.session_factory, [])
    imports = KnowledgeImportService(
        paths=app_paths, session_factory=storage.session_factory,
        artifact_service=ArtifactService(storage.session_factory), knowledge_repository=KnowledgeRepository(),
        execution=ImportExecution(
            scheduler=scheduler,
        ),
    )
    scheduler.register_handler(KnowledgeImportHandler(imports))
    try:
        source = tmp_path / "cancel.txt"
        source.write_text("Cancel before dispatch", encoding="utf-8")
        key = imports.enqueue_file(source).import_id
        with pytest.raises(TimeoutError):
            imports.wait_for_import(key, timeout=0)
        assert imports.cancel_import(key)
        with pytest.raises(ValidationError) as stopped:
            imports.wait_for_import(key)
        assert stopped.value.error_code == "knowledge_import_cancelled"
        assert stopped.value.retryable
        assert not imports.cancel_import(key)
        assert imports.job_outcome(key)[0] == "cancelled"
        with storage.session_factory() as session:
            assert session.exec(select(JobRow).where(JobRow.reference == key)).one().status is JobStatus.CANCELLED
    finally:
        scheduler.shutdown()
        imports.shutdown()


def test_import_finishes_before_retrieval_and_identifies_reuse(import_document):
    first = import_document("inventory")
    second = import_document("inventory")
    assert first.status is ImportCompletion.CANONICAL_READY
    assert second.status is ImportCompletion.REUSED
    assert second.document_id == first.document_id


def test_startup_dispatches_existing_and_missing_derivations_once(app_paths, storage, import_document):
    existing, missing = import_document("first"), import_document("second")
    for startup in range(2):
        scheduler = JobScheduler(storage.session_factory, [])
        service = KnowledgeDerivationService(
            paths=app_paths, session_factory=storage.session_factory, scheduler=scheduler
        )
        scheduler.register_handler(KnowledgeDerivationHandler(service))
        try:
            if startup == 0:
                first_id = service.enqueue_generation(
                    existing.document_id, existing.canonical_generation_id, existing.import_id
                )
                assert service.status_for_import(missing.import_id) is None
            scheduler.start()
            assert scheduler.wait_idle(10)
            with storage.session_factory() as session:
                attempts = {row.import_id: row.id for row in session.exec(select(KnowledgeDerivationRow))}
                jobs = {row.reference: (row.id, row.status) for row in session.exec(select(JobRow))}
            assert attempts.keys() == {existing.import_id, missing.import_id}
            assert attempts[existing.import_id] == first_id
            assert jobs.keys() == set(attempts.values())
            assert all(status is JobStatus.SUCCEEDED for _, status in jobs.values())
            if startup == 0:
                first_jobs = jobs
            else:
                assert jobs == first_jobs
        finally:
            scheduler.shutdown()
            service.shutdown()


@pytest.mark.parametrize("scheduled", [False, True], ids=["standalone", "scheduler"])
def test_projection_write_failure_preserves_prior_units_and_allows_retry(
    app_paths,
    storage,
    import_document,
    monkeypatch,
    scheduled,
):
    imported = import_document("stock")
    initial = KnowledgeDerivationService(paths=app_paths, session_factory=storage.session_factory, start_worker=False)
    try:
        first = initial.status_for_import(imported.import_id)
        assert initial.derive_now(first.job_id).retrieval_ready
    finally:
        initial.shutdown()
    knowledge = KnowledgeService(storage.session_factory)
    old_matches = knowledge.lookup("inventory")
    assert [match.document_id for match in old_matches] == [imported.document_id]

    with storage.session_factory() as session:
        attempt = KnowledgeDerivationRow(
            document_id=imported.document_id,
            canonical_generation_id=imported.canonical_generation_id,
            import_id=imported.import_id,
            attempt_number=2,
            retry_of=first.job_id,
        )
        session.add(attempt)
        session.commit()
        attempt_id = attempt.id
    query = KnowledgeTaskQueryService(storage.session_factory)
    assert query.has_active_work()
    assert not query.has_active_work(library_id="other")

    replace_units = KnowledgeRepository.replace_units

    def fail_after_write(repo, session, **kwargs):
        replace_units(repo, session, **kwargs)
        raise RuntimeError("injected publication failure")

    monkeypatch.setattr(KnowledgeRepository, "replace_units", fail_after_write)
    scheduler = JobScheduler(storage.session_factory, []) if scheduled else None
    service = KnowledgeDerivationService(paths=app_paths, session_factory=storage.session_factory, scheduler=scheduler)
    try:
        if scheduler is not None:
            scheduler.register_handler(KnowledgeDerivationHandler(service))
            scheduler.start()
            assert scheduler.wait_idle(10)
            with storage.session_factory() as session:
                job = session.exec(select(JobRow).where(JobRow.reference == attempt_id)).one()
                assert job.status is JobStatus.FAILED
                assert job.error_summary == service.job_outcome(attempt_id)[1]
        else:
            service._queue.join()
        failed = service.status_for_import(imported.import_id)
        assert failed.job_id == attempt_id
        assert (failed.status, failed.error_code, failed.retryable) == ("failed", "knowledge_derivation_failed", True)
        assert knowledge.lookup("inventory") == old_matches
        assert not query.has_active_work()

        monkeypatch.setattr(KnowledgeRepository, "replace_units", replace_units)
        retry_id = service.retry_for_import(imported.import_id)
        if scheduler is not None:
            assert scheduler.wait_idle(10)
        else:
            service._queue.join()
        assert retry_id != attempt_id
        assert service.job_outcome(attempt_id)[0] == "failed"
        assert service.job_outcome(retry_id) == ("succeeded", None)
        assert [match.document_id for match in knowledge.lookup("inventory")] == [imported.document_id]
    finally:
        if scheduler is not None:
            scheduler.shutdown()
        service.shutdown()


def test_retry_from_import_row_rebuilds_only_failed_content(app_paths, storage, import_document, monkeypatch):
    imported = import_document("inventory")
    service = KnowledgeDerivationService(paths=app_paths, session_factory=storage.session_factory, start_worker=False)
    query = KnowledgeTaskQueryService(storage.session_factory)
    actions = KnowledgeTaskActions(Mock(spec=KnowledgeImportService), service, Mock(spec=KnowledgeIndexService))

    def fail_publication(*args, **kwargs):
        raise RuntimeError("injected publication failure")

    try:
        first = service.status_for_import(imported.import_id)
        with monkeypatch.context() as failure:
            failure.setattr(KnowledgeRepository, "replace_units", fail_publication)
            service.run_unit(first.job_id)
        [task] = query.list_tasks()
        assert task.job_reference == imported.import_id
        assert task.owner_id == first.job_id and task.can_retry

        actions.retry(task)
        retry = service.status_for_import(imported.import_id)
        assert retry.job_id != first.job_id
        assert service.derive_now(retry.job_id).retrieval_ready
        [completed] = query.list_tasks()
        assert completed.job_reference == task.job_reference
        assert completed.status == "succeeded"
    finally:
        service.shutdown()


def test_standalone_derivation_processes_next_job_after_stale_reference(app_paths, storage, import_document, caplog):
    finished = Event()
    service = KnowledgeDerivationService(
        paths=app_paths,
        session_factory=storage.session_factory,
        retrieval_ready_notifier=lambda library_id: finished.set(),
    )
    try:
        imported = import_document("stock")
        missing = reserve_ids(storage.session_factory)[0]
        service.notify(missing)
        queued = service.enqueue_generation(imported.document_id, imported.canonical_generation_id, imported.import_id)
        assert finished.wait(timeout=10)
        assert service.job_outcome(queued) == ("succeeded", None)
        assert f"could not finish job {missing}" in caplog.text
        with pytest.raises(ValueError, match="does not exist"):
            service.run_unit(missing)
    finally:
        service.shutdown()
