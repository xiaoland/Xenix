from threading import Event

import pytest
from PySide6.QtCore import QPoint, QRect, QUrl, Qt
from PySide6.QtWidgets import QWidget

from scripts.ui_lab.audit_scenarios import SyntheticAudit, SyntheticJobs
from tests.ui.scenario_adapter import attach_scenario, capture
from xenix.services.audit_contracts import AuditReference, CatalogScope, ThreadScope
from xenix.ui.async_read import AsyncRead
from xenix.ui.job_center import JobCenterView
from xenix.ui.results_view import ResultsView


def test_read_channel_coalesces_and_discards_late_results(qtbot):
    owner = QWidget()
    qtbot.addWidget(owner)
    channel = AsyncRead(owner)
    entered, release = Event(), Event()
    delivered, executed = [], []
    channel.loaded.connect(delivered.append)

    def slow():
        entered.set()
        release.wait(3)
        return "old"

    try:
        channel.submit(slow)
        qtbot.waitUntil(entered.is_set)
        channel.submit(lambda: executed.append("obsolete"))
        channel.submit(lambda: "current")
        release.set()
        qtbot.waitUntil(lambda: delivered == ["current"])
        assert executed == []
    finally:
        release.set()
        channel.shutdown()


@pytest.mark.parametrize("fail", [True, False])
def test_polling_keeps_the_current_read_and_coalesces_only_the_followup(qtbot, fail):
    owner = QWidget()
    qtbot.addWidget(owner)
    channel = AsyncRead(owner)
    delivered = []
    channel.loaded.connect(delivered.append)
    entered, release = Event(), Event()

    def slow():
        entered.set()
        release.wait(3)
        if fail:
            raise RuntimeError("unavailable")
        return "first"

    try:
        channel.refresh(slow)
        qtbot.waitUntil(entered.is_set)
        channel.refresh(lambda: "obsolete")
        channel.refresh(lambda: "last")
        release.set()
        qtbot.waitUntil(lambda: not channel.busy)
        if fail:
            assert len(delivered) == 1 and isinstance(delivered[0], RuntimeError)
        else:
            assert delivered == ["first", "last"]
    finally:
        release.set()
        channel.shutdown()


@pytest.mark.parametrize("source", ["results", "jobs"])
def test_filter_keeps_old_rows_inert_until_latest_read_and_ignores_polling(qtbot, monkeypatch, source):
    from xenix.ui import motion

    monkeypatch.setattr(motion, "duration", lambda _widget, limit: limit)
    if source == "results":
        service = SyntheticAudit("multiple-results")
        view = ResultsView(service=service, preview=lambda *_: None, thread_id=201)
        table, read, term = view._list, "list_outputs", "合并"
    else:
        service = SyntheticJobs()
        view = JobCenterView(service)
        table, read, term = view._table, "list_jobs", "采购"
    qtbot.addWidget(view, before_close_func=lambda _: view.shutdown())
    view.show()
    qtbot.waitUntil(lambda: table.rowCount() > 1)
    original = getattr(service, read)
    entered, release = Event(), Event()

    def slow(*args, **kwargs):
        entered.set()
        release.wait(3)
        return original(*args, **kwargs)

    monkeypatch.setattr(service, read, slow)
    try:
        view._search.setText("none")
        qtbot.waitUntil(entered.is_set)
        view._search.setText(term)
        status = view._catalog_state if source == "results" else view._summary
        assert status.text() != view._rows.tr("Filtering…")
        qtbot.waitUntil(lambda: status.text() == view._rows.tr("Filtering…"))
        assert table.isVisible() and table.rowCount() > 1 and not table.isEnabled()
        qtbot.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=table.visualItemRect(table.item(0, 0)).center())
        assert view._view.currentWidget() is view._catalog
    finally:
        release.set()
    qtbot.waitUntil(lambda: table.rowCount() == 1 and table.isEnabled())
    assert term in table.item(0, 0).text()
    fade = view._rows._fade
    assert fade.state() == fade.State.Running
    fade.setCurrentTime(fade.duration())
    previous = table.item(0, 0)
    view.refresh()
    qtbot.waitUntil(lambda: table.item(0, 0) is not previous)
    assert fade.state() == fade.State.Stopped
    view._search.clear()
    qtbot.waitUntil(lambda: table.rowCount() > 1 and table.isEnabled())
    view.hide()
    assert fade.state() == fade.State.Stopped


def test_explanation_evidence_back_and_missing_file(qtbot):
    service = SyntheticAudit()
    source = service.details["dataset:102"].summary
    source.thread_id = 202
    source.thread_title = "Earlier analysis"
    dialog = ResultsView(service=service, preview=lambda *_: None, thread_id=201)
    qtbot.addWidget(dialog)
    try:
        dialog.resize(280, 360)
        dialog.show()
        qtbot.waitUntil(lambda: dialog._list.rowCount() == 1)
        cell = dialog._list.visualItemRect(dialog._list.item(0, 0)).center()
        qtbot.mouseClick(dialog._list.viewport(), Qt.MouseButton.LeftButton, pos=cell)
        qtbot.waitUntil(lambda: dialog._detail_page.detail is not None)
        assert "平均偏差约 12 件" in dialog._detail_page._explanation.text()
        assert dialog._detail_page._sources.isVisible()
        assert ">合并后的区域销量</a>" in dialog._detail_page._sources.text()
        assert not dialog._detail_page._evidence.isVisible()
        dialog._detail_page._evidence_toggle.click()
        assert dialog._detail_page._evidence.isVisible()
        qtbot.waitUntil(lambda: dialog._detail_page.verticalScrollBar().maximum() > 0)
        assert dialog._detail_page._evidence.height() >= dialog._detail_page._evidence.heightForWidth(dialog._detail_page._evidence.width())
        qtbot.waitUntil(lambda: dialog._detail_page._raw.y() >= dialog._detail_page._evidence.y() + dialog._detail_page._evidence.height())
        assert "test_size" not in dialog._detail_page._explanation.text()
        assert dialog._detail_page._context.isHidden()
        assert dialog._detail_page._files.isHidden() and dialog._detail_page._open.isEnabled()
        original = dialog._detail_page.detail.summary.reference
        dialog._detail_page._activate(QUrl("audit:dataset:102"))
        qtbot.waitUntil(lambda: dialog._detail_page.detail is not None and dialog._detail_page.detail.summary.reference.kind == "dataset")
        assert dialog._back.isVisible()
        assert dialog._detail_page._context.isVisible() and "Earlier analysis" in dialog._detail_page._context.text()
        with qtbot.waitSignal(dialog.thread_requested, check_params_cb=lambda thread_id: thread_id == 202):
            dialog._detail_page._context.linkActivated.emit("origin")
        dialog._back.click()
        qtbot.waitUntil(lambda: dialog._detail_page.detail is not None and dialog._detail_page.detail.summary.reference == original)
        assert dialog._detail_page._evidence.isVisible()
        service.details["model:105"].files[0].available = False
        dialog.refresh()
        qtbot.waitUntil(lambda: not dialog._detail_page._open.isEnabled())
        assert dialog._detail_page._open.text() == dialog.tr("File unavailable")
        dialog.set_scope(CatalogScope.EMPTY)
        assert dialog._list.rowCount() == 0
        assert not dialog._detail_page._open.isEnabled()
        assert dialog._detail_page._explanation.text() == ""
        assert dialog._catalog_state.text() == dialog.tr("Open a conversation to see its results.")
        assert dialog._search.isHidden() and dialog._refresh.isHidden()
        dialog.set_scope(ThreadScope(201))
        qtbot.waitUntil(lambda: dialog._list.rowCount() == 1)
    finally:
        dialog.shutdown()


@pytest.mark.ui_capture
def test_single_task_result_opens_directly_and_can_return_to_tasks(qapp, qtbot):
    _spec, handle = attach_scenario(qapp, qtbot, "centers.navigation")
    inspector = handle.root
    inspector.resize(_spec.viewport_width, _spec.viewport_height)
    inspector.show()
    jobs = inspector._jobs_view
    results = inspector._results_view
    qtbot.waitUntil(lambda: jobs._selected_reference() == "ml:103" and jobs._outputs_button.isEnabled())
    assert jobs._source.isHidden()
    jobs._outputs_button.click()
    assert not jobs.isVisible()
    qtbot.waitUntil(lambda: results._detail_page.detail is not None)
    assert results._detail_page.detail.summary.reference == AuditReference(kind="model", id=105)
    opened = []
    results.artifact_requested.connect(opened.append)
    capture(inspector, "result-overview")
    results._detail_page._open.click()
    assert opened == ["artifact://111"]
    results._detail_page._job.click()
    assert jobs.isVisible() and jobs.window() is inspector
    qtbot.waitUntil(jobs._back.isVisible)
    assert jobs._selected_reference() == "ml:103"
    assert not jobs._diagnostics.isVisible()
    capture(inspector, "task-overview")
    jobs._disclosure.click()
    assert jobs._diagnostics.isVisible() and "ml:103" in jobs._diagnostics.text()
    jobs._back.click()
    qtbot.waitUntil(lambda: jobs._table.isVisible() and jobs._table.rowCount() == 3)
    assert jobs._search.text() == "" and not jobs._search.isVisible()
    capture(inspector, "task-list")
    jobs._filters.toggle.click()
    qtbot.waitUntil(jobs._search.isVisible)

    def bounds(widget):
        return QRect(widget.mapTo(inspector, QPoint()), widget.size())

    job_bounds = bounds(jobs._search), bounds(jobs._refresh_button)
    job_filter_start = bounds(jobs._domain_filter).topLeft()
    job_row_height = jobs._table.rowHeight(0)
    inspector._tabs.setCurrentIndex(0)
    assert results._back.isVisible()
    results._back.click()
    qtbot.waitUntil(lambda: results._list.isVisible() and results._list.rowCount() == 1)
    assert results._clear_task.isVisible()
    assert not results._search.isVisible()
    results._filters.toggle.click()
    qtbot.waitUntil(results._search.isVisible)
    assert bounds(results._category).topLeft() == job_filter_start
    assert (bounds(results._search), bounds(results._refresh)) == job_bounds
    assert results._list.rowHeight(0) == job_row_height

    results._search.setText("no matching record")
    qtbot.waitUntil(lambda: results._catalog_state.text() == results.tr("No matching results"))
    assert not results._list.isVisible()
    assert bounds(results._search) == job_bounds[0]
    empty_state = bounds(results._catalog_state)

    inspector._tabs.setCurrentIndex(2)
    jobs._search.setText("no matching task")
    qtbot.waitUntil(lambda: jobs._summary.text() == jobs.tr("No matching tasks."))
    assert not jobs._table.isVisible()
    assert bounds(jobs._search) == job_bounds[0]
    assert bounds(jobs._summary) == empty_state
    inspector.hide()
    assert not results._timer.isActive() and not jobs._refresh_timer.isActive()
    handle.cleanup()


@pytest.mark.parametrize("variant", ["multiple-results", "referenced-result"])
def test_results_catalog_preserves_task_and_reference_filters(qtbot, variant):
    service = SyntheticAudit(variant)
    view = ResultsView(service=service, preview=lambda *_: None, thread_id=201)
    qtbot.addWidget(view, before_close_func=lambda _: view.shutdown())
    view.show()
    if variant == "multiple-results":
        view.focus_task(103)
        qtbot.waitUntil(lambda: view._list.rowCount() == 2)
        assert view._list.isVisible() and view._detail_page.detail is None and view._clear_task.isVisible()
        assert {item.reference.key for item in view._items} == {"artifact:110", "model:105"}
    else:
        qtbot.waitUntil(lambda: view._list.rowCount() == 1)
        assert view._items[0].reference.key == "model:105"
        view._membership.setCurrentIndex(view._membership.findData("referenced"))
        qtbot.waitUntil(lambda: bool(view._items) and view._items[0].reference.key == "dataset:101")


def test_failed_partial_output_and_read_retry_remain_distinct(qtbot, monkeypatch):
    service = SyntheticAudit("awaiting-interpretation")
    service.details["model:105"].summary.status = "failed"
    service.details["model:105"].evidence["error"] = "Evaluation failed after the model was saved."
    monkeypatch.setattr("xenix.ui.results_view.report_exception", lambda exc: None)
    dialog = ResultsView(service=service, preview=lambda *_: None, thread_id=201)
    qtbot.addWidget(dialog)
    try:
        dialog.show()
        dialog.focus_reference(AuditReference(kind="model", id=105))
        qtbot.waitUntil(lambda: dialog._detail_page.detail is not None)
        assert dialog.tr("Failed") == dialog._detail_page._status.text()
        assert dialog._detail_page._state.isHidden()
        assert dialog._detail_page._open.isEnabled()
        service.fail = True
        dialog._back.click()
        dialog.refresh()
        qtbot.waitUntil(lambda: not dialog._timer.isActive())
        assert dialog.tr("Results could not be loaded. Retry with Refresh.") == dialog._catalog_state.text()
        service.fail = False
        dialog._refresh.click()
        qtbot.waitUntil(dialog._timer.isActive)
        dialog.focus_reference(AuditReference(kind="model", id=105))
        qtbot.waitUntil(lambda: dialog._detail_page.detail is not None and dialog._detail_page._state.isHidden())
    finally:
        dialog.shutdown()


def test_live_task_log_refresh_preserves_reading_position(qtbot):
    from xenix.services.ml.contracts import TaskLogEntry
    from xenix.ui.widgets.task_log_view import TaskLogView

    view = TaskLogView()
    qtbot.addWidget(view)
    view.resize(500, 180)
    view.show()
    logs = [TaskLogEntry(level="INFO", message=f"Record {index}") for index in range(100)]
    view.set_logs(logs)
    scrollbar = view._text.verticalScrollBar()
    scrollbar.setValue(10)
    view.set_logs([*logs, TaskLogEntry(level="INFO", message="New record")])
    assert scrollbar.value() == 10
