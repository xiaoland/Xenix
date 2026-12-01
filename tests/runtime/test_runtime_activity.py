import sqlite3
from pathlib import Path
from threading import Event, Thread
from unittest.mock import Mock

import pytest
from sqlalchemy import event
from sqlmodel import select

from xenix.services.job_scheduler import JobScheduler
from xenix.services.knowledge_job_handlers import KnowledgeIndexHandler
from xenix.services.ml.contracts import EvaluateTaskResult
from xenix.services.ml.evaluation import get_default_policy
from xenix.services.ml.types import EvaluationKind
from xenix.services.ml_job_handler import MLJobHandler
from xenix.services.ml_task_service import CreateMLTaskInput, MLTaskService
from xenix.services.runtime_activity import ApplicationActivityCoordinator, UpdateAdmissionError, activity_coordinator
from xenix.services.storage.models import JobDomain, JobRow, JobStatus, MLTaskStatus, MLTaskType, ProjectRow
from xenix.services.update_backup import create_update_backup


def test_update_is_blocked_while_work_is_active() -> None:
    coordinator = ApplicationActivityCoordinator()
    with coordinator.work("agent"):
        with pytest.raises(UpdateAdmissionError, match="agent"):
            coordinator.begin_update()
    coordinator.begin_update()
    with pytest.raises(UpdateAdmissionError, match="not accepting"):
        with coordinator.work("ml"):
            pass
    coordinator.cancel_update()
    assert coordinator.snapshot().accepting_work


@pytest.fixture
def ml_dispatch(storage, app_paths):
    def evaluate(entrypoint, task_dir, *, cancel_requested):
        result = EvaluateTaskResult(
            task_id=int(task_dir.name), model_key="test.evaluation", trained_model_id=1,
            evaluation_kind=EvaluationKind.SUMMARY, evaluation_policy=get_default_policy(EvaluationKind.SUMMARY),
        )
        (task_dir / "result.json").write_text(result.model_dump_json(), encoding="utf-8")
        return 0

    runner = Mock(max_concurrent_tasks=1)
    runner.run.side_effect = evaluate
    tasks = MLTaskService(storage.session_factory, app_paths, worker_runner=runner)
    handler = MLJobHandler(tasks)
    scheduler = JobScheduler(storage.session_factory, [handler])
    with storage.session_factory() as session:
        project = ProjectRow(name="Admission test")
        session.add(project)
        session.commit()
        project_id = project.id
    task = tasks.create_ml_task(CreateMLTaskInput(project_id=project_id, task_type=MLTaskType.EVALUATE))
    tasks.prepare_ml_task(task.id)
    try:
        yield scheduler, handler, tasks, task.id, runner
    finally:
        scheduler.shutdown()
        activity_coordinator.cancel_update()


def _ml_job(storage, task_id):
    with storage.session_factory() as session:
        return session.exec(select(JobRow).where(JobRow.domain == JobDomain.ML, JobRow.reference == task_id)).one()


def test_update_handoff_keeps_ml_queued_until_cancelled(storage, ml_dispatch):
    scheduler, _, tasks, task_id, runner = ml_dispatch
    knowledge_ran = Event()
    indexes = Mock()
    indexes.recover_pending.return_value = []
    indexes.run_unit.side_effect = lambda task: knowledge_ran.set()
    indexes.job_outcome.return_value = ("succeeded", None)
    scheduler.register_handler(KnowledgeIndexHandler(indexes))
    activity_coordinator.begin_update()
    scheduler.enqueue(JobDomain.ML, "evaluate", task_id)
    scheduler.enqueue(JobDomain.KNOWLEDGE, "index_build", 50)
    scheduler.start()
    assert knowledge_ran.wait(5)
    queued = _ml_job(storage, task_id)
    assert queued.status is JobStatus.QUEUED and queued.started_at is None
    with pytest.raises(UpdateAdmissionError):
        tasks.run_task(task_id)
    assert tasks.get_ml_task(task_id).status is MLTaskStatus.PENDING
    runner.run.assert_not_called()
    activity_coordinator.cancel_update()
    assert scheduler.wait_idle(10)
    runner.run.assert_called_once()
    assert _ml_job(storage, task_id).status is JobStatus.SUCCEEDED
    assert tasks.get_ml_task(task_id).status is MLTaskStatus.SUCCEEDED


def test_ml_claim_blocks_handoff_through_job_finalization(storage, ml_dispatch, monkeypatch):
    scheduler, handler, tasks, task_id, runner = ml_dispatch
    claimed, run_domain = Event(), Event()
    domain_finished, finish_job = Event(), Event()
    run = handler.run

    def observe_handler(job):
        claimed.set()
        assert run_domain.wait(10)
        result = run(job)
        domain_finished.set()
        assert finish_job.wait(10)
        return result

    monkeypatch.setattr(handler, "run", observe_handler)
    scheduler.enqueue(JobDomain.ML, "evaluate", task_id)
    scheduler.start()
    try:
        assert claimed.wait(5)
        assert _ml_job(storage, task_id).status is JobStatus.RUNNING
        assert tasks.get_ml_task(task_id).status is MLTaskStatus.PENDING
        with pytest.raises(UpdateAdmissionError, match=f"ml:{task_id}"):
            activity_coordinator.begin_update()
        run_domain.set()
        assert domain_finished.wait(10)
        assert tasks.get_ml_task(task_id).status is MLTaskStatus.SUCCEEDED
        assert _ml_job(storage, task_id).status is JobStatus.RUNNING
        with pytest.raises(UpdateAdmissionError, match=f"ml:{task_id}"):
            activity_coordinator.begin_update()
    finally:
        run_domain.set()
        finish_job.set()
    assert scheduler.wait_idle(5)
    runner.run.assert_called_once()
    assert _ml_job(storage, task_id).status is JobStatus.SUCCEEDED
    activity_coordinator.begin_update()


def test_worker_start_failure_releases_ml_admission_and_preserves_restart_policy(storage, ml_dispatch, monkeypatch):
    scheduler, handler, tasks, task_id, runner = ml_dispatch
    start_attempted = Event()
    start = Thread.start

    def fail_worker_start(thread):
        if thread.name == f"xenix-job-{task_id}":
            start_attempted.set()
            raise RuntimeError("Injected worker startup failure")
        start(thread)

    with monkeypatch.context() as patch:
        patch.setattr(Thread, "start", fail_worker_start)
        scheduler.enqueue(JobDomain.ML, "evaluate", task_id)
        scheduler.start()
        assert start_attempted.wait(5)
        scheduler.shutdown()
    activity_coordinator.begin_update()
    activity_coordinator.cancel_update()
    restarted = JobScheduler(storage.session_factory, [handler])
    try:
        restarted.start()
        assert restarted.wait_idle(5)
        orphan = _ml_job(storage, task_id)
        assert orphan.status is JobStatus.QUEUED and orphan.started_at is None
        assert tasks.get_ml_task(task_id).status is MLTaskStatus.PENDING
        runner.run.assert_not_called()
    finally:
        restarted.shutdown()


def test_ml_admission_survives_temporary_lock_on_job_outcome(storage, ml_dispatch, monkeypatch):
    scheduler, handler, tasks, task_id, runner = ml_dispatch
    domain_finished, finish_job, write_blocked = Event(), Event(), Event()
    run = handler.run

    def pause_after_domain(job):
        result = run(job)
        domain_finished.set()
        assert finish_job.wait(10)
        return result

    def shorten_job_write_timeout(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("UPDATE job SET"):
            cursor.execute("PRAGMA busy_timeout=10")

    def observe_write_error(context):
        if isinstance(context.original_exception, sqlite3.OperationalError):
            write_blocked.set()

    monkeypatch.setattr(handler, "run", pause_after_domain)
    event.listen(storage.engine, "before_cursor_execute", shorten_job_write_timeout)
    event.listen(storage.engine, "handle_error", observe_write_error)
    try:
        scheduler.enqueue(JobDomain.ML, "evaluate", task_id)
        scheduler.start()
        assert domain_finished.wait(10)
        with storage.engine.connect() as writer:
            writer.exec_driver_sql("BEGIN IMMEDIATE")
            finish_job.set()
            assert write_blocked.wait(5)
            assert not scheduler.wait_idle(0.3)
            assert tasks.get_ml_task(task_id).status is MLTaskStatus.SUCCEEDED
            assert _ml_job(storage, task_id).status is JobStatus.RUNNING
            with pytest.raises(UpdateAdmissionError):
                activity_coordinator.begin_update()
        assert scheduler.wait_idle(5)
        runner.run.assert_called_once()
        assert _ml_job(storage, task_id).status is JobStatus.SUCCEEDED
        activity_coordinator.begin_update()
    finally:
        finish_job.set()
        event.remove(storage.engine, "before_cursor_execute", shorten_job_write_timeout)
        event.remove(storage.engine, "handle_error", observe_write_error)


def test_update_backup_is_valid_and_retained(tmp_path: Path) -> None:
    database = tmp_path / "xenix.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE sample(value TEXT)")
        connection.execute("INSERT INTO sample VALUES ('kept')")
    backup = create_update_backup(database, tmp_path / "backups", from_version="1.0.0", to_version="1.0.1")
    assert Path(backup.database).is_file()
    assert Path(backup.metadata).is_file()
    with sqlite3.connect(backup.database) as connection:
        assert connection.execute("SELECT value FROM sample").fetchone() == ("kept",)
