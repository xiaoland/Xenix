"""Check the consumer composition through the actual global task inspector."""

from threading import Event

import pikepdf
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton
import pytest

from tests.support.ui_queries import find_control
from xenix.application_composition import build_workbench_window
from xenix.application_lifetime import ApplicationLifetime
from xenix.consumer import ConsumerSession
from xenix.i18n import TranslationManager
from xenix.services.job_service import JobStatus
from xenix.services.paddle_ocr import PaddleOcrDeploymentService
from xenix.ui.job_center import JobCenterView
from xenix.ui.software_update import SoftwareUpdateController


@pytest.fixture
def paused_ocr_install(monkeypatch, tmp_path):
    """Keep the preparation visible until cancellation and always release its worker before shutdown."""
    monkeypatch.setenv("XENIX_KNOWLEDGE_OCR_CATALOG", str(tmp_path / "absent.json"))
    monkeypatch.setattr(SoftwareUpdateController, "can_auto_check", False)
    # This fixture exercises a simulated install even on hosts without a native OCR archive.
    monkeypatch.setattr("xenix.application_composition._desktop_ocr", PaddleOcrDeploymentService)
    entered, release = Event(), Event()
    install = PaddleOcrDeploymentService.install

    def pause_download(deployment, progress, *, checkpoint):
        progress("downloading_bundle")
        entered.set()
        assert release.wait(20)
        checkpoint()
        return install(deployment, progress, checkpoint=checkpoint)

    monkeypatch.setattr(PaddleOcrDeploymentService, "install", pause_download)
    return entered, release


@pytest.fixture
def signed_out_workbench(qtbot, qapp, app_paths, storage, paused_ocr_install):
    entered, release = paused_ocr_install
    lifetime = ApplicationLifetime()
    handles = []
    try:
        window = build_workbench_window(
            paths=app_paths, context=storage, lifetime=lifetime, log_path=app_paths.logs / "test.log",
            translation_manager=TranslationManager(qapp, app_paths), on_services_ready=handles.append,
            consumer_session=ConsumerSession("http://127.0.0.1:8788"),
        )
        qtbot.addWidget(window)
        window.show()
        application, = handles
        yield window, application, entered, release
    finally:
        release.set()
        lifetime.close()


@pytest.mark.slow
def test_signed_out_consumer_can_retry_ocr_from_global_jobs(qtbot, tmp_path, signed_out_workbench):
    window, application, entered, release = signed_out_workbench
    source = tmp_path / "scan.pdf"
    with pikepdf.Pdf.new() as pdf:
        pdf.add_blank_page()
        pdf.save(source)
    application.knowledge_import.enqueue_file(source)
    qtbot.waitUntil(entered.is_set, timeout=45_000)
    source.unlink()
    qtbot.mouseClick(find_control(window, "workbench.background-tasks", QPushButton), Qt.MouseButton.LeftButton)
    view = find_control(window, "workbench.jobs", JobCenterView)
    table = view._table
    qtbot.waitUntil(lambda: table.rowCount() == 2)

    def open_preparation(status):
        item = next(table.item(i, 0) for i in range(table.rowCount())
                    if table.item(i, 0).data(Qt.ItemDataRole.UserRole).kind == "ocr_preparation"
                    and table.item(i, 0).data(Qt.ItemDataRole.UserRole).status == status)
        qtbot.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=table.visualItemRect(item).center())

    open_preparation(JobStatus.RUNNING)
    assert "Downloading OCR" in view._detail.toPlainText()
    qtbot.mouseClick(view._cancel_button, Qt.MouseButton.LeftButton)
    release.set()
    assert application.agent.scheduler.wait_idle(30)
    view.refresh()
    qtbot.waitUntil(view._retry_button.isVisible)
    assert "cancelled" in view._detail.toPlainText()
    assert not view._cancel_button.isVisible()
    qtbot.mouseClick(view._retry_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not view._retry.busy)
    assert application.agent.scheduler.wait_idle(45)
    view.refresh()
    qtbot.waitUntil(lambda: table.rowCount() == 4)
    open_preparation(JobStatus.FAILED)
    assert "Update Xenix" in view._detail.toPlainText()
    attempts = application.knowledge_import.list_imports()
    assert len(attempts) == 2
    assert all(i.retryable for i in attempts)
    assert {i.error_code for i in attempts} == {"knowledge_ocr_cancelled", "knowledge_ocr_catalog_unavailable"}
