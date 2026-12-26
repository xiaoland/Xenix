"""Connected product-path acceptance: real MainWindow -> Harness -> LLM -> SQLite -> restart.

Unlike mocked UI unit tests, this suite wires the real production services and
database end-to-end, stubbing only the outermost HTTP transport boundary, and
reopens a fresh MainWindow against the same SQLite state to verify persistence
across restarts.
"""

from __future__ import annotations

import io
import json
import os
from http.client import HTTPMessage
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request

import pytest

from PySide6.QtCore import QPoint, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QContextMenuEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QLabel,
    QListWidget,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTextBrowser,
    QToolButton,
)
from pytestqt.qtbot import QtBot
from sqlmodel import col, select

from scripts.ui_lab.driver import settle_scenario
from scripts.ui_lab.verification import verify_scenario
from tests.support.ui_queries import find_control
from tests.ui.connected_window import ConnectedWindows, completion, model_switch_settings
from xenix.services.artifact_service import ArtifactService, RegisterArtifactInput, build_artifact_uri
from xenix.services.audit_contracts import ArtifactDerivation, AuditReference, ExecutionOrigin, ProjectScope
from xenix.services.audit_service import AuditQueryService
from xenix.services.llm import (
    FrozenLLMSettingsSource,
    LLMProviderConfig,
    LLMService,
    LLMSettings,
)
from xenix.services.project_workspace import ProjectWorkspaceService
from xenix.services.storage.bootstrap import StorageContext
from xenix.services.storage.models import (
    ArtifactKind, ConversationMessageKind, ConversationMessageRow, ConversationThreadRow,
    DatasetImportRow, DatasetRow, ProjectRow,
)
from xenix.ui.conversation.widgets import UserMessageBody
from xenix.ui.diagnostics import CapturePolicy, capture_ui_artifacts
from xenix.ui.results_view import ResultsView
from xenix.ui.main_window import MainWindow


@pytest.mark.parametrize("fail_first", [False, True], ids=["new-thread", "recover-after-401"])
def test_desktop_composer_model_switch_persists_and_survives_window_restart(
    qtbot: QtBot,
    connected_windows: ConnectedWindows,
    storage: StorageContext,
    monkeypatch: pytest.MonkeyPatch,
    fail_first: bool,
) -> None:
    settings = model_switch_settings()
    dispatched: list[tuple[str, str, list[str]]] = []
    answer = "Verified response via beta/analyst-model"
    evidence = os.environ.get("XENIX_UI_ARTIFACT_DIR")
    output = Path(evidence) / "conversation" if evidence and fail_first else None
    timeline: list[dict[str, object]] = []

    def respond(request: Request, *, timeout: float) -> io.BytesIO:
        assert isinstance(request.data, bytes)
        payload = json.loads(request.data)
        users = [message["content"] for message in payload["messages"] if message["role"] == "user"]
        dispatched.append((request.full_url, payload["model"], users))
        if payload["model"] == "default-model":
            raise HTTPError(request.full_url, 401, "Unauthorized", HTTPMessage(), io.BytesIO(b"{}"))
        assert request.get_header("Authorization") == "Bearer beta-key"
        return completion(answer)

    monkeypatch.setattr("xenix.services.llm.providers.request.urlopen", respond)

    def checkpoint(window: MainWindow, stage: str, expected_users: list[str]) -> None:
        replied = stage != "failed"

        def check_messages() -> None:
            bubbles = [body for body in window.findChildren(UserMessageBody) if body.isVisible()]
            bubbles.sort(key=lambda body: body.mapTo(window, QPoint()).y())
            assert [body.document().toPlainText().strip() for body in bubbles] == expected_users
            answers = [
                browser.toPlainText().strip()
                for browser in window.findChildren(QTextBrowser, "chatMessageBody")
                if browser.isVisible()
            ]
            assert answers == ([answer] if replied else [])

        if output is not None:
            settle_scenario(window, lambda: window.conversation_idle)
        qtbot.waitUntil(check_messages, timeout=5_000)
        with storage.session_factory() as session:
            rows = session.exec(select(ConversationMessageRow).where(
                ConversationMessageRow.thread_id == window.conversation_thread_id,
            ).order_by(col(ConversationMessageRow.sequence_index))).all()
            roles = [row.kind.value for row in rows]
        assert roles == ["user"] * len(expected_users) + (["assistant"] if replied else [])
        if output is None:
            return
        folder = output / f"conversation.{stage}"
        capture_ui_artifacts(
            window, folder, reason="connected-conversation", scenario_id=folder.name,
            policy=CapturePolicy.SYNTHETIC,
        )
        report = verify_scenario(folder, reason="connected-conversation")
        assert report["complete"], report
        timeline.append({
            "stage": stage,
            "thread": window.conversation_thread_id,
            "model": find_control(window, "chat.composer.model-picker", QComboBox).currentData(),
            "notification_visible": find_control(window, "chat.notification.message", QLabel).isVisible(),
            "visible_questions": expected_users,
            "visible_reply": answer if replied else None,
            "stored_roles": roles,
            "requests": len(dispatched),
            "evidence": folder.name,
        })
        (output / "timeline.json").write_text(json.dumps(timeline, indent=2) + "\n", encoding="utf-8")

    first = connected_windows.open("initial", LLMService(FrozenLLMSettingsSource(settings)))
    find_control(first, "main.history.new-thread", QPushButton).click()
    picker = find_control(first, "chat.composer.model-picker", QComboBox)
    editor = find_control(first, "chat.composer.editor", QPlainTextEdit)
    send = find_control(first, "chat.composer.send-or-stop", QPushButton)
    notice = find_control(first, "chat.notification.message", QLabel)
    first_question = "Show Q4 sales"
    follow_up = "Summarize Q4 margin"
    if fail_first:
        assert picker.currentData() == "alpha/default-model"
        editor.setPlainText(first_question)
        QTest.mouseClick(send, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: first.conversation_idle and notice.isVisible(), timeout=10_000)
        assert "did not accept the API key" in notice.text()
        assert dispatched == [("https://alpha.example.test/v1/chat/completions", "default-model", [first_question])]
        assert editor.toPlainText() == ""
        assert first.conversation_thread_id is not None
        checkpoint(first, "failed", [first_question])

    first_thread = first.conversation_thread_id
    picker.setCurrentIndex(picker.findData("beta/analyst-model"))
    assert picker.currentData() == "beta/analyst-model"
    editor.setPlainText(follow_up)
    assert send.isEnabled()
    users = [first_question, follow_up] if fail_first else [follow_up]
    QTest.mouseClick(send, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: first.conversation_idle and len(dispatched) == len(users), timeout=10_000)
    assert not notice.isVisible()
    assert dispatched[-1] == ("https://beta.example.test/v1/chat/completions", "analyst-model", users)
    thread = first.conversation_thread_id
    assert thread is not None and (not fail_first or thread == first_thread)
    checkpoint(first, "replied", users)
    first.close()

    reopened = connected_windows.open("reopened", LLMService(FrozenLLMSettingsSource(settings)))
    recent = find_control(reopened, "main.history.thread-list", QListWidget)
    item = next(recent.item(i) for i in range(recent.count()) if recent.item(i).data(Qt.ItemDataRole.UserRole) == thread)
    QTest.mouseClick(recent.viewport(), Qt.MouseButton.LeftButton, pos=recent.visualItemRect(item).center())
    assert reopened.conversation_thread_id == thread
    assert find_control(reopened, "chat.composer.model-picker", QComboBox).currentData() == "beta/analyst-model"
    assert not find_control(reopened, "chat.notification.message", QLabel).isVisible()
    checkpoint(reopened, "reopened", users)
    assert len(dispatched) == len(users)
    reopened.close()


def test_project_home_starts_and_resumes_an_analysis_with_scoped_data(
    qtbot: QtBot, connected_windows: ConnectedWindows, storage: StorageContext,
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer = "Analysis complete."

    monkeypatch.setattr("xenix.services.llm.providers.request.urlopen", lambda request, *, timeout: completion(answer))
    monkeypatch.setattr("xenix.ui.project_workspace.prompt_text", lambda *_args: ("Agent Analysis", True))
    settings = LLMSettings(
        providers=[LLMProviderConfig(
            key="local",
            base_url="https://local.example.test",
            api_key="test-key",
            models=["analyst"],
            streaming_enabled=False,
        )],
        default_fq_model_key="local/analyst",
    )
    llm_service = LLMService(FrozenLLMSettingsSource(settings))
    window = connected_windows.open("initial", llm_service)
    find_control(window, "main.navigation.projects", QPushButton).click()
    create = find_control(window, "workbench.project.create", QPushButton)
    assert create.isVisible()
    create.click()
    with storage.session_factory() as session:
        project_id = session.exec(select(ProjectRow)).one().id
    assert not find_control(window, "workbench.project.inspect", QPushButton).isVisible()

    def submit_file(name: str) -> int:
        path = tmp_path / f"{name}.csv"
        path.write_text("region,sales\nEast,84\n", encoding="utf-8")
        composer = window._thread_detail_view.composer
        composer.add_local_files([str(path)])
        composer.editor.setPlainText("Summarize sales.")
        assert composer.send_button.isEnabled()
        composer.send_button.click()
        qtbot.waitUntil(lambda: window.conversation_idle, timeout=10_000)
        assert "Analysis complete." in " ".join(
            browser.toPlainText() for browser in window.findChildren(QTextBrowser)
        ), find_control(window, "chat.notification.message", QLabel).text()
        thread = window.conversation_thread_id
        assert thread is not None
        return thread

    find_control(window, "main.history.new-thread", QPushButton).click()
    independent_thread = submit_file("independent")
    local_draft = tmp_path / "not-sent.csv"
    local_draft.write_text("region,sales\nNorth,107\n", encoding="utf-8")
    composer = window._thread_detail_view.composer
    composer.add_local_files([str(local_draft)])
    composer.editor.setPlainText("Independent draft")

    find_control(window, "main.navigation.projects", QPushButton).click()
    projects = find_control(window, "workbench.project.list", QListWidget)
    assert projects.count() == 1
    QTest.mouseClick(projects.viewport(), Qt.MouseButton.LeftButton, pos=projects.visualItemRect(projects.item(0)).center())
    find_control(window, "workbench.project.new-analysis", QPushButton).click()
    assert window.conversation_thread_id is None
    assert composer.editor.toPlainText() == "" and not composer.attached_files
    project_thread = submit_file("weekly")
    assert project_thread != independent_thread
    find_control(window, "workbench.conversation.project", QPushButton).click()
    data = find_control(window, "workbench.project.datasets", QListWidget)
    assert [data.item(i).text() for i in range(data.count())] == ["weekly"]
    with storage.session_factory() as session:
        datasets = {row.name: row for row in session.exec(select(DatasetRow))}
        assert datasets["weekly"].project_id == project_id
        assert datasets["independent"].project_id != project_id
        for dataset in datasets.values():
            source = session.get(DatasetImportRow, dataset.import_id)
            assert source is not None and source.project_id == dataset.project_id
    recent = find_control(window, "main.history.thread-list", QListWidget)
    standalone = next(item for i in range(recent.count())
                      if (item := recent.item(i)).data(Qt.ItemDataRole.UserRole) == independent_thread)
    QTest.mouseClick(recent.viewport(), Qt.MouseButton.LeftButton, pos=recent.visualItemRect(standalone).center())
    assert composer.editor.toPlainText() == "Independent draft"
    assert composer.attached_files == [str(local_draft.resolve())]
    window.close()

    reopened = connected_windows.open("reopened", llm_service)
    find_control(reopened, "main.navigation.projects", QPushButton).click()
    projects = find_control(reopened, "workbench.project.list", QListWidget)
    assert projects.count() == 1
    QTest.mouseClick(projects.viewport(), Qt.MouseButton.LeftButton, pos=projects.visualItemRect(projects.item(0)).center())
    find_control(reopened, "workbench.project.continue", QPushButton).click()
    assert reopened.conversation_thread_id == project_thread
    assert any("Analysis complete." in body.toPlainText() for body in reopened.findChildren(QTextBrowser))

    reused_thread_id, dataset_id = _reuse_registered_dataset(qtbot, storage, reopened, project_id, project_thread)
    result_id = _register_weekly_result(storage, tmp_path, reused_thread_id, dataset_id)
    answer = f"[Open weekly total]({build_artifact_uri(result_id)})"
    _follow_weekly_result(qtbot, reopened, result_id, reused_thread_id, dataset_id)
    reopened.close()


def _reuse_registered_dataset(
    qtbot: QtBot, storage: StorageContext, reopened: MainWindow, project_id: int, project_thread: int,
) -> tuple[int, int]:
    # Build a new analysis in the same project from a registered input, without copying the file.
    find_control(reopened, "main.history.new-thread", QPushButton).click()
    draft_editor = reopened._thread_detail_view.composer.editor
    draft_editor.setPlainText("Reuse the weekly sales table.")
    picker = find_control(reopened, "workbench.composer.project-picker", QComboBox)
    assert picker.currentText() == "No project"
    model_picker = find_control(reopened, "chat.composer.model-picker", QComboBox)
    assert picker.height() == model_picker.height()
    assert picker.width() >= picker.fontMetrics().horizontalAdvance(picker.currentText()) + 50
    picker.setCurrentIndex(picker.findData(project_id))
    assert reopened.conversation_thread_id is None
    assert draft_editor.toPlainText() == "Reuse the weekly sales table."
    assert not find_control(reopened, "workbench.inspect", QPushButton).isVisible()
    with storage.session_factory() as session:
        assert len(session.exec(select(ConversationThreadRow)).all()) == 2
        dataset_id = session.exec(select(col(DatasetRow.id)).where(DatasetRow.name == "weekly")).one()
    find_control(reopened, "chat.composer.attach-files", QPushButton).click()
    menu = reopened._thread_detail_view.composer._attachments_menu
    assert menu.isVisible()
    action = menu.findChild(QAction, "workbenchAttachRegisteredData")
    assert action is not None
    QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(action).center())
    qtbot.waitUntil(lambda: any(button.isVisible() and button.text() == "weekly"
                               for button in reopened.findChildren(QPushButton)))
    button = next(button for button in reopened.findChildren(QPushButton)
                  if button.isVisible() and button.text() == "weekly")
    button.click()
    assert not reopened._inspector._tabs.isVisible()
    qtbot.waitUntil(lambda: any(table.isVisible() for table in reopened.findChildren(QTableWidget)))
    preview = next(table for table in reopened.findChildren(QTableWidget) if table.isVisible())
    cell = preview.item(0, 0)
    assert cell is not None and cell.text() == "East"
    find_control(reopened, "workbench.inspector.use-data", QPushButton).click()
    assert not reopened._inspector.isVisible()
    composer = reopened._thread_detail_view.composer
    assert [state.label for state in composer.attachment_states.values()] == ["weekly"]
    composer.editor.setPlainText("Reuse the weekly sales table.")
    composer.send_button.click()
    qtbot.waitUntil(lambda: reopened.conversation_idle, timeout=10_000)
    reused_thread_id = reopened.conversation_thread_id
    assert reused_thread_id is not None and reused_thread_id != project_thread
    with storage.session_factory() as session:
        assert len(session.exec(select(DatasetRow)).all()) == 2
        thread = session.get(ConversationThreadRow, reused_thread_id)
        assert thread is not None and thread.project_id == project_id
        user_turn = session.exec(select(ConversationMessageRow).where(
            ConversationMessageRow.thread_id == reused_thread_id,
            ConversationMessageRow.kind == ConversationMessageKind.USER,
        )).one()
        assert any(block.get("dataset_id") == dataset_id for block in user_turn.content_payload["blocks"])
    assert not composer.attached_files
    return reused_thread_id, dataset_id


def _register_weekly_result(
    storage: StorageContext, tmp_path: Path, reused_thread_id: int, dataset_id: int,
) -> int:
    result_path = tmp_path / "weekly-total.csv"
    result_path.write_text("region,total\nEast,84\n", encoding="utf-8")
    result = ArtifactService(storage.session_factory).register_artifact(RegisterArtifactInput(
        title="Weekly total", kind=ArtifactKind.REPORT, absolute_path=str(result_path),
        derivation=ArtifactDerivation(
            operation="regional_total",
            origin=ExecutionOrigin(thread_id=reused_thread_id, explanation="Add sales by region."),
            inputs=[AuditReference(kind="dataset", id=dataset_id)],
        ),
    ))
    return result.id


def _headers(table: QTableWidget) -> list[str]:
    headers = []
    for column in range(table.columnCount()):
        item = table.horizontalHeaderItem(column)
        assert item is not None
        headers.append(item.text())
    return headers


def _follow_weekly_result(
    qtbot: QtBot, reopened: MainWindow, result_id: int, reused_thread_id: int, dataset_id: int,
) -> None:
    composer = reopened._thread_detail_view.composer
    composer.editor.setPlainText("Show the result.")
    composer.send_button.click()
    qtbot.waitUntil(lambda: reopened.conversation_idle, timeout=10_000)
    browser = next(body for body in reopened.findChildren(QTextBrowser) if "Open weekly total" in body.toPlainText())
    link = browser.document().find("Open weekly total").charFormat().anchorHref()
    assert link
    browser.anchorClicked.emit(QUrl(link))
    qtbot.waitUntil(lambda: any(table.isVisible() for table in reopened.findChildren(QTableWidget)))
    preview = next(table for table in reopened.findChildren(QTableWidget) if table.isVisible())
    assert _headers(preview) == ["region", "total"]
    results = find_control(reopened, "workbench.results", ResultsView)
    assert results.isVisible() and reopened is results.window()
    detail = results._detail_page.detail
    assert detail is not None and detail.summary.reference == AuditReference(kind="artifact", id=result_id)
    assert "Add sales by region." in results._detail_page._explanation.text()
    assert not results._detail_page._evidence.isVisible()
    results._detail_page._evidence_toggle.click()
    assert results._detail_page._evidence.isVisible() and f"audit:dataset:{dataset_id}" in results._detail_page._evidence.text()
    results._detail_page._evidence.linkActivated.emit(f"audit:dataset:{dataset_id}")
    qtbot.waitUntil(lambda: isinstance(results._detail_page._preview, QTableWidget) and results._detail_page._preview.isVisible())
    dataset_preview = results._detail_page._preview
    assert isinstance(dataset_preview, QTableWidget)
    assert _headers(dataset_preview)[1] == "sales"
    results._detail_page._data.click()
    assert not results.isVisible()
    qtbot.waitUntil(lambda: any(
        table.isVisible() and table.columnCount() > 1 and _headers(table)[1] == "sales"
        for table in reopened.findChildren(QTableWidget)
    ))
    results_back = next(button for button in reopened.findChildren(QPushButton)
                        if button.isVisible() and button.text() == results.tr("Back to result"))
    results_back.click()
    detail = results._detail_page.detail
    assert results.isVisible() and detail is not None
    assert detail.summary.reference == AuditReference(kind="dataset", id=dataset_id)
    results._back.click()
    qtbot.waitUntil(lambda: results._detail_page.detail is not None and results._detail_page.detail.summary.reference.id == result_id
                    and results._detail_page.detail.summary.reference.kind == "artifact")
    assert results._detail_page._evidence.isVisible()
    find_control(reopened, "workbench.inspector.close", QToolButton).click()
    assert reopened.conversation_thread_id == reused_thread_id
    assert composer.editor.isVisible()


def _move_from_sidebar(
    owner: MainWindow, thread_id: int, destination: str | None, *, excluded: str | None = None,
) -> None:
    history = find_control(owner, "main.history.thread-list", QListWidget)
    item = next(history.item(i) for i in range(history.count())
                if history.item(i).data(Qt.ItemDataRole.UserRole) == thread_id)
    position = history.visualItemRect(item).center()

    def choose() -> None:
        menu = QApplication.activePopupWidget()
        assert isinstance(menu, QMenu)
        try:
            if destination is None:
                action = next(action for action in menu.actions() if action.text() == "Remove from project")
            else:
                move = next(action for action in menu.actions() if action.text() == "Move to project")
                menu.setActiveAction(move)
                QTest.keyClick(menu, Qt.Key.Key_Right)
                submenu = move.menu()
                assert isinstance(submenu, QMenu) and submenu.isVisible()
                names = {action.text() for action in submenu.actions()}
                assert destination in names and excluded not in names
                menu = submenu
                action = next(action for action in menu.actions() if action.text() == destination)
            QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(action).center())
        finally:
            popup = QApplication.activePopupWidget()
            while isinstance(popup, QMenu):
                popup.close()
                popup = QApplication.activePopupWidget()

    QTimer.singleShot(0, choose)
    event = QContextMenuEvent(
        QContextMenuEvent.Reason.Mouse, position, history.viewport().mapToGlobal(position),
    )
    QApplication.sendEvent(history.viewport(), event)

def test_moving_a_conversation_keeps_its_draft_and_prior_data(
    qtbot: QtBot, connected_windows: ConnectedWindows, storage: StorageContext,
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "xenix.services.llm.providers.request.urlopen", lambda request, *, timeout: completion("Analysis complete."),
    )
    llm = LLMService(FrozenLLMSettingsSource(LLMSettings(
        providers=[LLMProviderConfig(
            key="local", base_url="https://local.example.test", api_key="test-key", models=["analyst"],
            streaming_enabled=False,
        )],
        default_fq_model_key="local/analyst",
    )))
    projects = ProjectWorkspaceService(storage.session_factory)
    first = projects.create_project("Weekly & sales")
    second = projects.create_project("Follow-up")
    window = connected_windows.open("initial", llm)
    composer = window._thread_detail_view.composer

    def send_file(name: str) -> None:
        path = tmp_path / f"{name}.csv"
        path.write_text("region,sales\nEast,84\n", encoding="utf-8")
        composer.add_local_files([str(path)])
        composer.send_button.click()
        qtbot.waitUntil(lambda: window.conversation_idle, timeout=10_000)

    composer.editor.setPlainText("Summarize sales.")
    send_file("before-move")
    thread_id = window.conversation_thread_id
    assert thread_id is not None
    result_path = tmp_path / "result.csv"
    result_path.write_text("region,total\nEast,84\n", encoding="utf-8")
    result = ArtifactService(storage.session_factory).register_artifact(RegisterArtifactInput(
        title="Weekly total", kind=ArtifactKind.REPORT, absolute_path=str(result_path),
        derivation=ArtifactDerivation(
            operation="regional_total",
            origin=ExecutionOrigin(thread_id=thread_id, explanation="Summarize sales by region."),
        ),
    ))
    audit = AuditQueryService(storage.session_factory)
    composer.editor.setPlainText("Continue from the prior data")

    _move_from_sidebar(window, thread_id, "Weekly && sales")
    assert window.conversation_thread_id == thread_id
    assert composer.editor.toPlainText() == "Continue from the prior data"
    project_label = find_control(window, "workbench.conversation.project", QPushButton)
    assert project_label.isVisible() and project_label.text() == "Weekly && sales"
    assert [row.id for row in projects.overview(first.id).conversations] == [thread_id]
    assert [item.reference.id for item in audit.list_outputs(ProjectScope(first.id))] == [result.id]

    find_control(window, "workbench.inspect", QPushButton).click()
    window._inspector.show_data()
    qtbot.waitUntil(lambda: any(
        button.isVisible() and button.text() == "before-move" for button in window.findChildren(QPushButton)
    ))
    prior_data = next(button for button in window.findChildren(QPushButton)
                      if button.isVisible() and button.text() == "before-move")
    prior_data.click()
    qtbot.waitUntil(lambda: any(table.isVisible() for table in window.findChildren(QTableWidget)))
    preview = next(table for table in window.findChildren(QTableWidget) if table.isVisible())
    cell = preview.item(0, 0)
    assert cell is not None and cell.text() == "East"

    send_file("after-move")
    # A project's data covers its conversations' tables, including those used before the move.
    assert [dataset.name for dataset in projects.overview(first.id).datasets] == ["after-move", "before-move"]
    window.close()

    reopened = connected_windows.open("reopened", llm)
    reopened._history_panel.open_thread(thread_id)
    project_label = find_control(reopened, "workbench.conversation.project", QPushButton)
    assert project_label.text() == "Weekly && sales"
    _move_from_sidebar(reopened, thread_id, "Follow-up", excluded="Weekly && sales")
    assert project_label.text() == "Follow-up"
    assert not projects.overview(first.id).conversations
    assert [row.id for row in projects.overview(second.id).conversations] == [thread_id]
    assert not audit.list_outputs(ProjectScope(first.id))
    assert [item.reference.id for item in audit.list_outputs(ProjectScope(second.id))] == [result.id]

    _move_from_sidebar(reopened, thread_id, None)
    assert reopened.conversation_thread_id == thread_id and project_label.isHidden()
    assert not projects.overview(second.id).conversations
    with storage.session_factory() as session:
        thread = session.get(ConversationThreadRow, thread_id)
        assert thread is not None and thread.project_id is None
        datasets = {dataset.name: dataset.project_id for dataset in session.exec(select(DatasetRow))}
        assert datasets["before-move"] != first.id and datasets["after-move"] == first.id
