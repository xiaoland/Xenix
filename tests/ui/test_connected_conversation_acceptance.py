"""Connected product-path acceptance: real MainWindow -> Harness -> LLM -> SQLite -> restart.

Unlike mocked UI unit tests, this suite wires the real production services and
database end-to-end, stubbing only the outermost HTTP transport boundary, and
reopens a fresh MainWindow against the same SQLite state to verify persistence
across restarts.
"""

from __future__ import annotations

from pathlib import Path

from typing import Any

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QContextMenuEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QListWidget,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTextBrowser,
    QToolButton,
)
from pytestqt.qtbot import QtBot
from sqlmodel import select

from tests.support.ui_queries import find_control
from xenix.services.agent import AgentHarnessService
from xenix.services.artifact_service import ArtifactService, RegisterArtifactInput, build_artifact_uri
from xenix.services.audit_contracts import ArtifactDerivation, AuditReference, ExecutionOrigin, ProjectScope
from xenix.services.audit_service import AuditQueryService
from xenix.services.dataset_service import DatasetService
from xenix.services.job_service import JobQueryService
from xenix.services.link_router import LinkRouter
from xenix.services.llm import (
    AgentToolRegistry,
    FrozenLLMSettingsSource,
    LLMConversationService,
    LLMProviderConfig,
    LLMService,
    LLMSettings,
    OpenAICompatibleChatProvider,
)
from xenix.services.project_workspace import ProjectWorkspaceService
from xenix.services.storage.models import (
    ArtifactKind, ConversationMessageKind, ConversationMessageRow, ConversationThreadRow,
    DatasetImportRow, DatasetRow, ProjectRow,
)
from xenix.ui.results_view import ResultsView
from xenix.ui.job_center import JobCenterView
from xenix.ui.history import HarnessHistoryAdapter
from xenix.ui.chat_workspace import ConversationServices
from xenix.ui.main_window import MainWindow, WorkbenchWindows
from xenix.ui.workbench_inspector import WorkbenchInspector
from xenix.ui.windows.auxiliary import AuxiliaryWindowCoordinator


def _build_connected_window(
    qtbot: QtBot,
    *,
    storage,
    tmp_path,
    llm_service: LLMService,
) -> MainWindow:
    artifact_service = ArtifactService(storage.session_factory)
    conversation_service = LLMConversationService(
        session_factory=storage.session_factory,
        tool_registry=AgentToolRegistry(paged_results_dir=tmp_path / "pages"),
        llm_service=llm_service,
    )
    datasets = DatasetService(storage.session_factory, storage.paths)
    harness = AgentHarnessService(
        conversation_service=conversation_service,
        dataset_service=datasets,
        llm_service=llm_service,
    )
    artifacts = artifact_service
    window = MainWindow(
        conversation=ConversationServices(
            session=harness,
            models=llm_service,
            artifacts=artifacts,
            link_router=LinkRouter(artifact_service=artifact_service),
            current_locale=lambda: "en_US",
        ),
        history_port=HarnessHistoryAdapter(harness),
        project_workspace=ProjectWorkspaceService(storage.session_factory),
        windows=WorkbenchWindows(
            inspector=lambda owner: WorkbenchInspector(
                AuditQueryService(storage.session_factory),
                artifacts,
                datasets,
                lambda owner: JobCenterView(JobQueryService(storage.session_factory), parent=owner),
                owner,
            ),
            auxiliary=lambda owner: AuxiliaryWindowCoordinator(
            owner,
            settings_factory=lambda _parent: None,  # type: ignore[arg-type,return-value]
            knowledge_factory=None,
        ),
        ),
    )
    qtbot.addWidget(window)
    window.show()
    return window


def _model_switch_settings() -> LLMSettings:
    return LLMSettings(
        providers=[
            LLMProviderConfig(
                key="alpha",
                display_name="Alpha",
                base_url="https://alpha.example.test",
                api_key="alpha-key",
                models=["default-model"],
                streaming_enabled=False,
            ),
            LLMProviderConfig(
                key="beta",
                display_name="Beta",
                base_url="https://beta.example.test",
                api_key="beta-key",
                models=["analyst-model"],
                streaming_enabled=False,
            ),
        ],
        default_fq_model_key="alpha/default-model",
    )


def test_desktop_composer_model_switch_persists_and_survives_window_restart(
    qtbot: QtBot,
    storage,
    tmp_path,
    monkeypatch,
) -> None:
    settings = _model_switch_settings()
    dispatched: list[dict[str, Any]] = []

    def fake_post_json(self: OpenAICompatibleChatProvider, payload: dict[str, Any]) -> dict[str, Any]:
        dispatched.append(
            {
                "provider_key": self.provider_key,
                "base_url": self._base_url,
                "api_key": self._api_key,
                "model": payload["model"],
            }
        )
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": f"Verified response via {self.provider_key}/{payload['model']}",
                    }
                }
            ]
        }

    monkeypatch.setattr(OpenAICompatibleChatProvider, "_post_json", fake_post_json)
    llm_service = LLMService(FrozenLLMSettingsSource(settings))

    # Session 1: switch to beta/analyst-model via the semantic UI control, send, observe reply.
    first_window = _build_connected_window(
        qtbot,
        storage=storage,
        tmp_path=tmp_path,
        llm_service=llm_service,
    )
    find_control(first_window, "main.history.new-thread", QPushButton).click()
    picker = find_control(first_window, "chat.composer.model-picker", QComboBox)
    editor = find_control(first_window, "chat.composer.editor", QPlainTextEdit)
    send_button = find_control(first_window, "chat.composer.send-or-stop", QPushButton)

    target_index = picker.findData("beta/analyst-model")
    assert target_index >= 0
    picker.setCurrentIndex(target_index)
    editor.setPlainText("Summarize Q4 margin")
    qtbot.mouseClick(send_button, Qt.MouseButton.LeftButton)

    qtbot.waitUntil(
        lambda: first_window.conversation_idle and len(dispatched) == 1,
        timeout=10_000,
    )
    assert dispatched == [
        {
            "provider_key": "beta",
            "base_url": "https://beta.example.test",
            "api_key": "beta-key",
            "model": "analyst-model",
        }
    ]
    assert any(
        "Verified response via beta/analyst-model" in browser.toPlainText()
        for browser in first_window.findChildren(QTextBrowser)
    )
    first_window.close()

    # Session 2: reopen a fresh MainWindow against the same SQLite database and verify continuity.
    reopened_window = _build_connected_window(
        qtbot,
        storage=storage,
        tmp_path=tmp_path,
        llm_service=llm_service,
    )
    recent = find_control(reopened_window, "main.history.thread-list", QListWidget)
    qtbot.mouseClick(recent.viewport(), Qt.MouseButton.LeftButton, pos=recent.visualItemRect(next(recent.item(row) for row in range(recent.count()) if isinstance(recent.item(row).data(Qt.ItemDataRole.UserRole), int))).center())
    reopened_picker = find_control(reopened_window, "chat.composer.model-picker", QComboBox)
    assert reopened_picker.currentData() == "beta/analyst-model"
    assert any(
        "Verified response via beta/analyst-model" in browser.toPlainText()
        for browser in reopened_window.findChildren(QTextBrowser)
    )
    reopened_window.close()


def test_project_home_starts_and_resumes_an_analysis_with_scoped_data(
    qtbot: QtBot, storage, tmp_path, monkeypatch,
) -> None:
    answer = "Analysis complete."

    def fake_post_json(self, payload):
        return {"choices": [{"message": {"role": "assistant", "content": answer}}]}

    monkeypatch.setattr(OpenAICompatibleChatProvider, "_post_json", fake_post_json)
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
    window = _build_connected_window(qtbot, storage=storage, tmp_path=tmp_path, llm_service=llm_service)
    find_control(window, "main.navigation.projects", QPushButton).click()
    create = find_control(window, "workbench.project.create", QPushButton)
    assert create.isVisible()
    create.click()
    with storage.session_factory() as session:
        project_id = session.exec(select(ProjectRow)).one().id
    assert not find_control(window, "workbench.project.inspect", QPushButton).isVisible()

    def submit_file(name: str) -> None:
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
        ), window._thread_detail_view.notification_bar._message.text()

    find_control(window, "main.history.new-thread", QPushButton).click()
    submit_file("independent")
    independent_thread = window.conversation_thread_id
    local_draft = tmp_path / "not-sent.csv"
    local_draft.write_text("region,sales\nNorth,107\n", encoding="utf-8")
    composer = window._thread_detail_view.composer
    composer.add_local_files([str(local_draft)])
    composer.editor.setPlainText("Independent draft")

    find_control(window, "main.navigation.projects", QPushButton).click()
    projects = find_control(window, "workbench.project.list", QListWidget)
    assert projects.count() == 1
    qtbot.mouseClick(projects.viewport(), Qt.MouseButton.LeftButton, pos=projects.visualItemRect(projects.item(0)).center())
    find_control(window, "workbench.project.new-analysis", QPushButton).click()
    assert window.conversation_thread_id is None
    assert composer.editor.toPlainText() == "" and not composer.attached_files
    submit_file("weekly")
    project_thread = window.conversation_thread_id
    assert project_thread != independent_thread
    find_control(window, "workbench.conversation.project", QPushButton).click()
    data = find_control(window, "workbench.project.datasets", QListWidget)
    assert [data.item(i).text() for i in range(data.count())] == ["weekly"]
    with storage.session_factory() as session:
        datasets = {row.name: row for row in session.exec(select(DatasetRow))}
        assert datasets["weekly"].project_id == project_id
        assert datasets["independent"].project_id != project_id
        for dataset in datasets.values():
            assert session.get(DatasetImportRow, dataset.import_id).project_id == dataset.project_id
    recent = find_control(window, "main.history.thread-list", QListWidget)
    standalone = next(item for i in range(recent.count())
                      if (item := recent.item(i)).data(Qt.ItemDataRole.UserRole) == independent_thread)
    qtbot.mouseClick(recent.viewport(), Qt.MouseButton.LeftButton, pos=recent.visualItemRect(standalone).center())
    assert composer.editor.toPlainText() == "Independent draft"
    assert composer.attached_files == [str(local_draft.resolve())]
    window.close()

    reopened = _build_connected_window(qtbot, storage=storage, tmp_path=tmp_path, llm_service=llm_service)
    find_control(reopened, "main.navigation.projects", QPushButton).click()
    projects = find_control(reopened, "workbench.project.list", QListWidget)
    assert projects.count() == 1
    qtbot.mouseClick(projects.viewport(), Qt.MouseButton.LeftButton, pos=projects.visualItemRect(projects.item(0)).center())
    find_control(reopened, "workbench.project.continue", QPushButton).click()
    assert reopened.conversation_thread_id == project_thread
    assert any("Analysis complete." in body.toPlainText() for body in reopened.findChildren(QTextBrowser))

    reused_thread_id, dataset_id = _reuse_registered_dataset(qtbot, storage, reopened, project_id, project_thread)
    result_id = _register_weekly_result(storage, tmp_path, reused_thread_id, dataset_id)
    answer = f"[Open weekly total]({build_artifact_uri(result_id)})"
    _follow_weekly_result(qtbot, reopened, result_id, reused_thread_id, dataset_id)
    reopened.close()


def _reuse_registered_dataset(qtbot, storage, reopened, project_id, project_thread) -> tuple[int, int]:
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
        dataset_id = session.exec(select(DatasetRow.id).where(DatasetRow.name == "weekly")).one()
    find_control(reopened, "chat.composer.attach-files", QPushButton).click()
    menu = reopened._thread_detail_view.composer._attachments_menu
    assert menu.isVisible()
    action = menu.findChild(QAction, "workbenchAttachRegisteredData")
    qtbot.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(action).center())
    qtbot.waitUntil(lambda: any(button.isVisible() and button.text() == "weekly"
                               for button in reopened.findChildren(QPushButton)))
    button = next(button for button in reopened.findChildren(QPushButton)
                  if button.isVisible() and button.text() == "weekly")
    button.click()
    assert not reopened._inspector._tabs.isVisible()
    qtbot.waitUntil(lambda: any(table.isVisible() for table in reopened.findChildren(QTableWidget)))
    preview = next(table for table in reopened.findChildren(QTableWidget) if table.isVisible())
    assert preview.item(0, 0).text() == "East"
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
        assert session.get(ConversationThreadRow, reused_thread_id).project_id == project_id
        user_turn = session.exec(select(ConversationMessageRow).where(
            ConversationMessageRow.thread_id == reused_thread_id,
            ConversationMessageRow.kind == ConversationMessageKind.USER,
        )).one()
        assert any(block.get("dataset_id") == dataset_id for block in user_turn.content_payload["blocks"])
    assert not composer.attached_files
    return reused_thread_id, dataset_id


def _register_weekly_result(storage, tmp_path: Path, reused_thread_id: int, dataset_id: int) -> int:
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


def _follow_weekly_result(qtbot, reopened, result_id: int, reused_thread_id: int, dataset_id: int) -> None:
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
    assert [preview.horizontalHeaderItem(i).text() for i in range(preview.columnCount())] == ["region", "total"]
    results = find_control(reopened, "workbench.results", ResultsView)
    assert results.isVisible() and results.window() is reopened
    assert results._detail_page.detail.summary.reference == AuditReference(kind="artifact", id=result_id)
    assert "Add sales by region." in results._detail_page._explanation.text()
    assert not results._detail_page._evidence.isVisible()
    results._detail_page._evidence_toggle.click()
    assert results._detail_page._evidence.isVisible() and f"audit:dataset:{dataset_id}" in results._detail_page._evidence.text()
    results._detail_page._evidence.linkActivated.emit(f"audit:dataset:{dataset_id}")
    qtbot.waitUntil(lambda: isinstance(results._detail_page._preview, QTableWidget) and results._detail_page._preview.isVisible())
    assert results._detail_page._preview.horizontalHeaderItem(1).text() == "sales"
    results._detail_page._data.click()
    assert not results.isVisible()
    qtbot.waitUntil(lambda: any(
        table.isVisible() and table.columnCount() > 1 and table.horizontalHeaderItem(1).text() == "sales"
        for table in reopened.findChildren(QTableWidget)
    ))
    results_back = next(button for button in reopened.findChildren(QPushButton)
                        if button.isVisible() and button.text() == results.tr("Back to result"))
    results_back.click()
    assert results.isVisible() and results._detail_page.detail.summary.reference == AuditReference(kind="dataset", id=dataset_id)
    results._back.click()
    qtbot.waitUntil(lambda: results._detail_page.detail is not None and results._detail_page.detail.summary.reference.id == result_id
                    and results._detail_page.detail.summary.reference.kind == "artifact")
    assert results._detail_page._evidence.isVisible()
    find_control(reopened, "workbench.inspector.close", QToolButton).click()
    assert reopened.conversation_thread_id == reused_thread_id
    assert composer.editor.isVisible()


def _move_from_sidebar(
    qtbot: QtBot, owner: MainWindow, thread_id: int, destination: str | None, *, excluded: str | None = None,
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
                qtbot.keyClick(menu, Qt.Key.Key_Right)
                submenu = move.menu()
                assert submenu is not None and submenu.isVisible()
                names = {action.text() for action in submenu.actions()}
                assert destination in names and excluded not in names
                menu = submenu
                action = next(action for action in menu.actions() if action.text() == destination)
            qtbot.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(action).center())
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
    qtbot: QtBot, storage, tmp_path, monkeypatch,
) -> None:
    monkeypatch.setattr(
        OpenAICompatibleChatProvider,
        "_post_json",
        lambda *_args: {"choices": [{"message": {"role": "assistant", "content": "Analysis complete."}}]},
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
    window = _build_connected_window(qtbot, storage=storage, tmp_path=tmp_path, llm_service=llm)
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

    _move_from_sidebar(qtbot, window, thread_id, "Weekly && sales")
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
    assert preview.item(0, 0).text() == "East"

    send_file("after-move")
    # A project's data covers its conversations' tables, including those used before the move.
    assert [dataset.name for dataset in projects.overview(first.id).datasets] == ["after-move", "before-move"]
    window.close()

    reopened = _build_connected_window(qtbot, storage=storage, tmp_path=tmp_path, llm_service=llm)
    reopened._history_panel.open_thread(thread_id)
    project_label = find_control(reopened, "workbench.conversation.project", QPushButton)
    assert project_label.text() == "Weekly && sales"
    _move_from_sidebar(qtbot, reopened, thread_id, "Follow-up", excluded="Weekly && sales")
    assert project_label.text() == "Follow-up"
    assert not projects.overview(first.id).conversations
    assert [row.id for row in projects.overview(second.id).conversations] == [thread_id]
    assert not audit.list_outputs(ProjectScope(first.id))
    assert [item.reference.id for item in audit.list_outputs(ProjectScope(second.id))] == [result.id]

    _move_from_sidebar(qtbot, reopened, thread_id, None)
    assert reopened.conversation_thread_id == thread_id and project_label.isHidden()
    assert not projects.overview(second.id).conversations
    with storage.session_factory() as session:
        assert session.get(ConversationThreadRow, thread_id).project_id is None
        datasets = {dataset.name: dataset.project_id for dataset in session.exec(select(DatasetRow))}
        assert datasets["before-move"] != first.id and datasets["after-move"] == first.id
