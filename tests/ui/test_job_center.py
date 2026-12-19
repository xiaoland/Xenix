from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

from PySide6.QtCore import Qt

from xenix.services.audit_service import AuditQueryService
from xenix.services.job_scheduler import JobCapabilities
from xenix.services.job_service import JobDomain, JobItem, JobQueryService, JobStatus
from xenix.ui.job_center import JOB_PAGE_SIZE, JobCenterView


class _FakeScheduler:
    def __init__(self, *, can_cancel: bool = True, can_retry: bool = False) -> None:
        self.can_cancel = can_cancel
        self.can_retry = can_retry
        self.cancelled: list[tuple[JobDomain, int]] = []

    def capabilities(self, domain: JobDomain, reference: int) -> JobCapabilities:
        return JobCapabilities(can_cancel=self.can_cancel, can_retry=self.can_retry)

    def request_cancel(self, domain: JobDomain, reference: int) -> bool:
        self.cancelled.append((domain, reference))
        return True

    def request_retry(self, domain: JobDomain, reference: int) -> bool:
        return self.can_retry


def _job_item() -> JobItem:
    return JobItem(
        reference="ml:1",
        raw_reference=1,
        domain=JobDomain.ML,
        kind="fit",
        target="Quarterly sales",
        status=JobStatus.QUEUED,
        phase="queued",
        updated_at=datetime.now(timezone.utc),
    )


def test_job_center_filters_status_domain_and_search_through_qt(qtbot, storage, monkeypatch):
    service = JobQueryService(storage.session_factory)
    jobs = [replace(_job_item(), reference=f"ml:{status.value}", status=status) for status in JobStatus]
    knowledge = replace(
        _job_item(), reference="knowledge:failed", domain=JobDomain.KNOWLEDGE,
        status=JobStatus.FAILED, target="Policy.pdf",
    )
    def all_ml_jobs(thread_id):
        assert thread_id is None
        return jobs

    monkeypatch.setattr(service, "_ml_jobs", all_ml_jobs)
    monkeypatch.setattr(service, "_knowledge_jobs", lambda: [knowledge])
    dialog = JobCenterView(service)
    qtbot.addWidget(dialog)

    def references():
        return {
            dialog._table.item(row, 0).data(Qt.ItemDataRole.UserRole).reference
            for row in range(dialog._table.rowCount())
        }

    try:
        dialog.show()
        qtbot.waitUntil(lambda: dialog._table.rowCount() == 6)
        for status in JobStatus:
            dialog._status_filter.setCurrentIndex(dialog._status_filter.findData(status.value))
            expected = {f"ml:{status.value}"}
            if status == JobStatus.FAILED:
                expected.add(knowledge.reference)
            qtbot.waitUntil(lambda expected=expected: references() == expected)
        dialog._status_filter.setCurrentIndex(dialog._status_filter.findData(JobStatus.FAILED.value))
        dialog._domain_filter.setCurrentIndex(dialog._domain_filter.findData(JobDomain.KNOWLEDGE.value))
        dialog._search.setText("  POLICY  ")
        qtbot.waitUntil(lambda: references() == {knowledge.reference})
        dialog._search.setText("sales")
        qtbot.waitUntil(lambda: references() == set())
        dialog._domain_filter.setCurrentIndex(0)
        qtbot.waitUntil(lambda: references() == {"ml:failed"})
        dialog.retranslate_ui()
        qtbot.waitUntil(lambda: dialog._load is None)
        assert dialog._status_filter.currentData() == JobStatus.FAILED.value
        assert references() == {"ml:failed"}
        dialog._search.clear()
        dialog._status_filter.setCurrentIndex(0)
        qtbot.waitUntil(lambda: len(references()) == 6)
    finally:
        dialog.shutdown()


def test_retry_waits_for_the_displayed_job_to_catch_up_with_the_scheduler(qtbot, storage):
    scheduler = _FakeScheduler(can_cancel=False, can_retry=True)
    dialog = JobCenterView(JobQueryService(storage.session_factory), scheduler=scheduler)
    qtbot.addWidget(dialog)
    try:
        job = replace(_job_item(), status=JobStatus.RUNNING)
        dialog._render_jobs([job])
        dialog._open_details()
        assert dialog._retry_button.isHidden()
        assert dialog._cancel_button.isHidden()
        dialog._render_jobs([replace(job, status=JobStatus.CANCELLED)])
        assert not dialog._retry_button.isHidden()
        assert dialog._retry_button.isEnabled()
    finally:
        dialog.shutdown()


def test_job_center_cancel_routes_to_scheduler(qtbot, storage) -> None:
    scheduler = _FakeScheduler(can_cancel=True)
    dialog = JobCenterView(JobQueryService(storage.session_factory), scheduler=scheduler)
    qtbot.addWidget(dialog)
    try:
        dialog._render_jobs([_job_item()])
        dialog._table.selectRow(0)
        assert dialog._cancel_button.isEnabled()

        dialog._cancel_button.click()

        assert scheduler.cancelled == [(JobDomain.ML, 1)]
    finally:
        dialog.shutdown()


def test_job_center_disables_cancel_when_not_cancellable(qtbot, storage) -> None:
    scheduler = _FakeScheduler(can_cancel=False)
    dialog = JobCenterView(JobQueryService(storage.session_factory), scheduler=scheduler)
    qtbot.addWidget(dialog)
    try:
        dialog._render_jobs([_job_item()])
        dialog._table.selectRow(0)

        assert not dialog._cancel_button.isEnabled()
        dialog._cancel_button.click()
        assert scheduler.cancelled == []
    finally:
        dialog.shutdown()


def test_task_without_output_has_no_output_action_after_refresh(qtbot, storage, monkeypatch) -> None:
    service = JobQueryService(storage.session_factory)
    job = replace(_job_item(), reference="ml:103", raw_reference=103, thread_id=201, thread_title="Analysis")
    monkeypatch.setattr(service, "_ml_jobs", lambda _thread_id: [job])
    view = JobCenterView(
        service, thread_id=201, audit=AuditQueryService(storage.session_factory),
        ml_service=SimpleNamespace(get_task_details=lambda _task_id: SimpleNamespace(logs=[], artifacts=[])),
    )
    qtbot.addWidget(view)
    try:
        view.show()
        view.focus_task(103)
        qtbot.waitUntil(lambda: view._view.currentWidget() is view._detail_page
                       and not view._details_read.busy and not view._outputs_read.busy)
        assert view._outputs_button.isHidden() and view._source.isHidden()
        view.refresh()
        assert view._outputs_button.isHidden()
        qtbot.waitUntil(lambda: view._load is None and not view._details_read.busy and not view._outputs_read.busy)
        assert view._outputs_button.isHidden()
    finally:
        view.shutdown()


def test_job_center_load_more_reveals_lazy_page(qtbot, storage) -> None:
    dialog = JobCenterView(JobQueryService(storage.session_factory))
    qtbot.addWidget(dialog)
    try:
        # Below a full page the lazy-load control stays hidden.
        dialog._render_jobs([_job_item()])
        assert dialog._load_more_button.isHidden()

        # An exact full page has no extra result to load.
        dialog._render_jobs([_job_item() for _ in range(JOB_PAGE_SIZE)])
        assert dialog._load_more_button.isHidden()
        dialog._render_jobs([_job_item() for _ in range(JOB_PAGE_SIZE + 1)])
        assert not dialog._load_more_button.isHidden()
        assert dialog._table.rowCount() == JOB_PAGE_SIZE

        before = dialog._limit
        dialog._load_more()
        assert dialog._limit == before + JOB_PAGE_SIZE
    finally:
        dialog.shutdown()
