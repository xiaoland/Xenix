from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Callable
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QTimer, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QFrame, QLineEdit, QListWidget, QPushButton, QSplitterHandle, QToolButton
from pytestqt.qtbot import QtBot

from tests.ui.pytest_plugin import UiArtifactRegistry
from xenix.exceptions import ValidationError
from xenix.services.agent import (
    AgentHarnessStreamEvent,
    AttachmentImportProgress,
    AttachmentImportStatus,
    SubmitUserTurnInput,
)
from xenix.ui.chatbot import ComposerAttachmentStatus
from xenix.ui import chat_workspace
from xenix.services.agent.chatbot_events import (
    ChatbotEvent,
    ChatbotEventAuthor,
    ChatbotEventKind,
    ChatbotEventStatus,
    build_thinking_chatbot_event,
)
from xenix.services.agent.harness_service import MessageDraft, MessageDraftAttachment
from xenix.services.llm import FrozenLLMSettingsSource, LLMProviderConfig, LLMService, LLMSettings, LLMSettingsService
from xenix.services.project_workspace import ProjectWorkspaceService
from xenix.ui.main_window import MainWindow
from xenix.ui.conversation.message_editor import UserMessageEditor
from xenix.ui.conversation.shortcuts import ConversationShortcuts
from xenix.ui.history import HarnessHistoryAdapter
from xenix.ui.job_center import JobCenterView
from xenix.ui.windows.auxiliary import AuxiliaryWindowCoordinator


@dataclass
class _RecordedSubmission:
    submission: SubmitUserTurnInput
    on_event: Callable[[AgentHarnessStreamEvent], None]
    on_failure: Callable[[str, Exception], None]


class _ControlledExecutor:
    def __init__(self) -> None:
        self.submissions: list[_RecordedSubmission] = []
        self.shutdown_calls = 0

    def start(self, submission, *, on_event, on_failure) -> None:
        self.submissions.append(_RecordedSubmission(submission, on_event, on_failure))

    def shutdown(self) -> None:
        self.shutdown_calls += 1


class _Harness:
    def __init__(self) -> None:
        self.threads = [_thread(102, "Thread A"), _thread(101, "Thread B")]
        self.snapshots = {
            thread.id: _snapshot(thread.id, thread.title, [_text_event(thread.id + 1000, "stable")])
            for thread in self.threads
        }
        self.pause_thread = Mock()
        self.get_thread_snapshot = Mock(side_effect=lambda thread_id: self.snapshots[thread_id])
        self.project_chatbot_events = Mock(side_effect=lambda snapshot: list(snapshot.events))
        self.set_thread_model = Mock(side_effect=self._apply_thread_model)

    def _apply_thread_model(self, thread_id: int, fq_model_key: str):
        snapshot = self.snapshots[thread_id]
        snapshot.thread.selected_fq_model_key = fq_model_key
        return snapshot

    def list_threads(self):
        return self.threads


def _thread(thread_id: int, title: str) -> SimpleNamespace:
    return SimpleNamespace(id=thread_id, title=title, project_id=None, selected_fq_model_key=None)


def _snapshot(thread_id: int, title: str, events: list[ChatbotEvent] | None = None) -> SimpleNamespace:
    return SimpleNamespace(thread=_thread(thread_id, title), messages=[], events=events or [])


def _text_event(event_id: int, text: str) -> ChatbotEvent:
    return ChatbotEvent(
        id=str(event_id),
        kind=ChatbotEventKind.TEXT,
        author=ChatbotEventAuthor.ASSISTANT,
        status=ChatbotEventStatus.COMPLETED,
        text=text,
        content_blocks=[{"type": "text", "text": text}],
        source_message_ids=[event_id],
    )


def _window(qtbot: QtBot, ui_artifacts: UiArtifactRegistry, tmp_path, *, llm_service=None):
    executor = _ControlledExecutor()
    harness = _Harness()
    llm = llm_service or SimpleNamespace(model_options=lambda: [], default_fq_model_key=lambda: None)
    projects = Mock(spec=ProjectWorkspaceService)
    projects.list_projects.return_value = []
    window = MainWindow(
        current_locale=lambda: "en_US",
        agent_harness_service=harness,
        llm_service=llm,
        artifact_service=SimpleNamespace(resolve_uri=lambda _uri: None),
        link_router=Mock(),
        history_port=HarnessHistoryAdapter(harness),
        project_workspace=projects,
        audit=Mock(),
        datasets=Mock(),
        jobs_factory=lambda owner: JobCenterView(Mock(list_jobs=Mock(return_value=[])), parent=owner),
        auxiliary_factory=lambda owner: AuxiliaryWindowCoordinator(
            owner, settings_factory=Mock(), knowledge_factory=None,
        ),
        conversation_executor=executor,
    )
    qtbot.addWidget(window)
    ui_artifacts.register(window, name="main-window-conversation")
    window.show()
    window._history_panel.open_thread(102)
    return window, harness, executor


def _submit(view, text: str, attachment: Path | None = None) -> None:
    paths: list[str] = []
    if attachment is not None:
        attachment.write_text("a,b\n1,2\n", encoding="utf-8")
        view.composer.add_local_files([str(attachment)])
        paths = [str(attachment.resolve())]
    view.composer.editor.setPlainText(text)
    view.message_submitted.emit(text, paths, "")


def _snapshot_event(recorded, *, final: bool) -> AgentHarnessStreamEvent:
    return AgentHarnessStreamEvent(
        kind="snapshot", client_submission_id=recorded.submission.client_submission_id,
        thread_id=102, snapshot=_snapshot(102, "Thread A"), is_final=final,
    )


@pytest.mark.parametrize("focus_list", [False, True])
def test_analysis_search_opens_in_place_and_supports_keyboard_navigation(
    qtbot, ui_artifacts, tmp_path, focus_list, qtlog,
) -> None:
    from tests.support.ui_queries import find_control

    window, _harness, _executor = _window(qtbot, ui_artifacts, tmp_path)
    editor = window._thread_detail_view.composer.editor
    button = find_control(window, "workbench.search", QPushButton)
    dropdown = find_control(window, "workbench.search.dropdown", QFrame)
    query = find_control(window, "workbench.search.query", QLineEdit)
    listing = find_control(window, "workbench.search.results", QListWidget)
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    editor.setFocus()

    qtbot.keyClick(editor, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
    assert dropdown.isVisible() and dropdown.window() is window
    assert query.hasFocus()
    assert dropdown.mapToGlobal(dropdown.rect().topLeft()).y() > button.mapToGlobal(button.rect().bottomLeft()).y()
    qtbot.keyClick(query, Qt.Key.Key_Escape)
    assert editor.hasFocus()
    qtbot.waitUntil(dropdown.isHidden)

    qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
    query.setText("thread")
    assert listing.count() == 2
    if focus_list:
        qtbot.keyClick(query, Qt.Key.Key_Tab)
        assert listing.hasFocus()
    control = listing if focus_list else query
    qtbot.keyClick(control, Qt.Key.Key_Down)
    assert listing.currentItem().text() == "Thread B"
    qtbot.keyClick(control, Qt.Key.Key_Return)
    assert window.conversation_thread_id == 101
    qtbot.waitUntil(dropdown.isHidden)
    assert not any("editor that does not belong" in record.message for record in qtlog.records)

    qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
    assert dropdown.isVisible()
    qtbot.mouseClick(editor.viewport(), Qt.MouseButton.LeftButton)
    qtbot.waitUntil(dropdown.isHidden)


def test_search_retargets_from_visible_edge_without_moving_the_field(qtbot, ui_artifacts, tmp_path, monkeypatch):
    from xenix.ui import analysis_search, motion
    from xenix.ui.analysis_search import SearchEntry

    window, _, _ = _window(qtbot, ui_artifacts, tmp_path)
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    editor = window._thread_detail_view.composer.editor
    editor.setFocus()
    monkeypatch.setattr(analysis_search, "duration", lambda _widget, limit: limit)
    monkeypatch.setattr(motion, "duration", lambda _widget, limit: limit)
    search = window._search
    field, listing, slide = search._query, search._listing, search._expand
    entries = [SearchEntry("thread", i, f"Sales {i}") for i in range(10)]
    entries.insert(0, SearchEntry("project", 1, "Orders"))
    search.reveal(entries)
    assert field.hasFocus()
    slide.setCurrentTime(slide.duration() // 3)
    top = field.mapTo(window, QPoint())
    full = slide.endValue().height()
    assert 0 < search.height() < full
    slide.setCurrentTime(slide.duration())
    qtbot.keyClick(field, Qt.Key.Key_Up)
    assert listing.currentRow() == 10
    field.setText("sales")
    assert listing.currentRow() == 9 and listing.currentItem().text() == "Sales 9"
    field.setText("sales 9")
    assert listing.count() == 1 and listing.currentRow() == 0
    assert search.height() == full
    slide.setCurrentTime(slide.duration() // 4)
    shrinking = search.height()
    assert slide.endValue().height() < shrinking < full
    field.setText("sales 8")
    assert listing.item(0).text() == "Sales 8"
    assert field.hasFocus() and field.mapTo(window, QPoint()) == top
    fade = search._rows._fade
    fade.setCurrentTime(fade.duration() // 3)
    midway = listing.viewport().grab().toImage()
    field.setText("  SALES 8 ")
    assert fade.currentTime() == fade.duration() // 3
    fade.setCurrentTime(fade.duration())
    assert listing.viewport().grab().toImage() != midway
    field.setText("nothing")
    assert search._empty.isVisible() and not listing.count()
    qtbot.keyClick(field, Qt.Key.Key_Return)
    assert field.hasFocus() and search.isVisible()
    field.clear()
    assert search.height() == shrinking and listing.count() == len(entries)
    slide.setCurrentTime(slide.duration() // 2)
    expanded = search.height()
    assert shrinking < expanded < full and field.mapTo(window, QPoint()) == top
    qtbot.keyClick(field, Qt.Key.Key_Escape)
    assert editor.hasFocus() and search.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    slide.setCurrentTime(slide.duration() // 2)
    closing = search.height()
    assert 0 < closing < expanded
    qtbot.keyClick(editor, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
    assert field.hasFocus() and search.height() == closing
    assert not search.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    qtbot.waitUntil(lambda: search.height() == slide.endValue().height())
    qtbot.mouseClick(editor.viewport(), Qt.MouseButton.LeftButton)
    assert editor.hasFocus()
    qtbot.waitUntil(search.isHidden)


def test_search_reduced_motion_and_window_hide(qtbot, ui_artifacts, tmp_path):
    window, _, _ = _window(qtbot, ui_artifacts, tmp_path)
    search = window._search
    search.setStyleSheet(search.styleSheet() + "* { widget-animation-duration: 0; }")
    window._find_button.click()
    full = search.height()
    search._query.setText("thread b")
    assert 0 < search.height() < full
    assert search._rows._progress == 1.0
    window._find_button.click()
    assert search.isHidden()
    window._find_button.click()
    window.hide()
    window.show()
    assert search.isHidden()


@pytest.mark.parametrize("opener", ["_inspect_button", "_tasks_button"])
def test_inspector_slides_both_ways_and_reverses_in_place(
    qtbot, ui_artifacts, tmp_path, monkeypatch, opener,
) -> None:
    from xenix.ui import inspector_slide

    window, _, _ = _window(qtbot, ui_artifacts, tmp_path)
    window._inspector._audit.list_outputs.return_value = []
    monkeypatch.setattr(inspector_slide, "duration", lambda _widget, limit: limit)
    button = getattr(window, opener)
    slide = window._inspector_slide._slide
    available = window._workbench.width()
    button.click()
    full = window._inspector.width()
    slide.setCurrentTime(slide.duration() // 4)
    opening = window._splitter.sizes()[1]
    assert 0 < opening < full and window._workbench.width() < available
    assert window._inspector.width() == full
    button.click()
    assert not button.isChecked() and not window._inspector.isVisible()
    assert abs(window._splitter.sizes()[1] - opening) <= 1
    slide.setCurrentTime(slide.duration() // 4)
    closing = window._splitter.sizes()[1]
    assert 0 < closing < opening
    button.click()
    assert abs(window._splitter.sizes()[1] - closing) <= 1
    assert window._inspector.width() == full
    qtbot.waitUntil(lambda: window._splitter.sizes()[1] == full)
    window._inspector._close.click()
    slide.setCurrentTime(slide.duration() // 4)
    assert 0 < window._splitter.sizes()[1] < full
    qtbot.waitUntil(lambda: window._workbench.width() == available)
    assert window._inspector_slide.isHidden() and not button.isChecked()


def test_inspector_with_animation_disabled_moves_in_one_step(qtbot, ui_artifacts, tmp_path) -> None:
    window, _, _ = _window(qtbot, ui_artifacts, tmp_path)
    window._inspector._audit.list_outputs.return_value = []
    window._splitter.setStyleSheet("QSplitter { widget-animation-duration: 0; }")
    window._inspect_button.click()
    assert window._splitter.sizes()[1] == window._inspector.width() > 0
    window._inspect_button.click()
    assert window._splitter.sizes()[1] == 0 and window._inspector_slide.isHidden()


def test_inspector_remembers_width_when_reopened(qtbot, ui_artifacts, tmp_path) -> None:
    window, _, _ = _window(qtbot, ui_artifacts, tmp_path)
    window._inspector._audit.list_outputs.return_value = []
    # Keep the requested wide layout even on a 1024px Windows test desktop.
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    window.resize(1220, 730)
    window._inspect_button.click()
    qtbot.waitUntil(lambda: window._splitter.sizes()[1] == window._inspector.width())
    window._splitter.setSizes([600, 420])
    width = window._inspector.width()
    assert width > 350
    window._inspector._close.click()
    qtbot.waitUntil(lambda: window._splitter.sizes()[1] == 0)
    window._inspect_button.click()
    qtbot.waitUntil(lambda: abs(window._splitter.sizes()[1] - width) <= 1)
    assert abs(window._inspector.width() - width) <= 1


def test_fullscreen_sidebar_drag_resizes_the_sidebar_independently(qtbot, ui_artifacts, tmp_path) -> None:
    from tests.support.ui_queries import find_control

    window, _harness, _executor = _window(qtbot, ui_artifacts, tmp_path)
    window._inspector._audit.list_outputs.return_value = []
    window._history_panel.open_thread(101)
    sidebar = find_control(window, "main.history.panel", QFrame)
    handle = find_control(window, "workbench.sidebar.resize", QSplitterHandle)
    inspector = find_control(window, "workbench.inspect", QPushButton)
    window.showFullScreen()
    qtbot.waitUntil(lambda: window.isFullScreen() and handle.isVisible())
    initial = sidebar.width()
    start = handle.rect().center()
    end = start + QPoint(68, 0)
    qtbot.mousePress(handle, Qt.MouseButton.LeftButton, pos=start)
    QApplication.sendEvent(handle, QMouseEvent(
        QEvent.Type.MouseMove, QPointF(end), QPointF(handle.mapToGlobal(end)),
        Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    ))
    qtbot.mouseRelease(handle, Qt.MouseButton.LeftButton, pos=handle.rect().center())
    adjusted = sidebar.width()
    assert adjusted > initial
    inspector.click()
    assert window._inspector.isVisible() and sidebar.width() == adjusted
    inspector.click()
    assert sidebar.width() == adjusted


def test_composer_queues_and_prioritizes_steering_at_the_next_boundary(qtbot, ui_artifacts, tmp_path) -> None:
    window, _harness, executor = _window(qtbot, ui_artifacts, tmp_path)
    window._history_panel.open_thread(102)
    view = window._thread_detail_view
    _submit(view, "Active")
    active = executor.submissions[0]
    active.on_event(_snapshot_event(active, final=False))

    view.composer.editor.setPlainText("Ordinary follow-up")
    qtbot.keyClick(view.composer.editor, Qt.Key.Key_Return)
    view.composer.editor.setPlainText("Change direction")
    qtbot.keyClick(view.composer.editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)

    assert len(executor.submissions) == 1
    assert view.message_queue.isVisible()
    assert view.layout().indexOf(view.timeline) < view.layout().indexOf(view.message_queue) < view.layout().indexOf(view.composer)
    assert [row.text for row in view.message_queue._rows] == ["Change direction", "Ordinary follow-up"]
    active.on_event(_snapshot_event(active, final=True))
    steer = executor.submissions[1]
    assert steer.submission.text == "Change direction"
    steer.on_event(_snapshot_event(steer, final=True))
    followup = executor.submissions[2]
    assert followup.submission.text == "Ordinary follow-up"


@pytest.mark.parametrize(
    ("updated_models", "expected_model"),
    [
        (["broken", "working", "new"], "custom/working"),
        (["broken", "new"], "custom/new"),
    ],
)
def test_queued_message_uses_available_draft_model_after_settings_refresh(
    qtbot, ui_artifacts, tmp_path, app_paths, updated_models, expected_model,
) -> None:
    settings = LLMSettingsService(app_paths)
    settings.save(LLMSettings(
        providers=[LLMProviderConfig(key="custom", models=["broken", "working"])],
        default_fq_model_key="custom/broken",
    ))
    window, _harness, executor = _window(
        qtbot, ui_artifacts, tmp_path, llm_service=LLMService(settings),
    )
    window._history_panel.open_thread(102)
    view = window._thread_detail_view
    view.composer.editor.setPlainText("First request")
    qtbot.keyClick(view.composer.editor, Qt.Key.Key_Return)
    active = executor.submissions[0]
    assert active.submission.fq_model_key == "custom/broken"
    active.on_event(_snapshot_event(active, final=False))

    picker = view.composer.model_picker
    picker.setCurrentIndex(picker.findData("custom/working"))
    QApplication.sendEvent(window, QEvent(QEvent.Type.LanguageChange))
    window._auxiliary_windows.settings_saved.emit()
    assert picker.currentData() == "custom/working"

    settings.save(LLMSettings(
        providers=[LLMProviderConfig(key="custom", models=updated_models)],
        default_fq_model_key="custom/new",
    ))
    window._auxiliary_windows.settings_saved.emit()
    assert picker.findData("custom/new") >= 0
    view.composer.editor.setPlainText("Try another model")
    qtbot.keyClick(view.composer.editor, Qt.Key.Key_Return)
    active.on_failure(active.submission.client_submission_id, ValidationError("Request failed"))

    assert len(executor.submissions) == 2
    queued = executor.submissions[1].submission
    assert queued.thread_id == 102
    assert queued.fq_model_key == expected_model
    assert queued.text == "Try another model"


def test_chat_shortcuts_can_be_reassigned(qtbot, ui_artifacts, tmp_path) -> None:
    window, _harness, executor = _window(qtbot, ui_artifacts, tmp_path)
    view = window._thread_detail_view
    window._history_panel.open_thread(102)
    _submit(view, "Active")
    active = executor.submissions[0]
    active.on_event(_snapshot_event(active, final=False))

    view.composer.set_conversation_shortcuts(ConversationShortcuts(send="Ctrl+Return", steer="Return"))
    view.composer.editor.setPlainText("Queued using the remapped key")
    qtbot.keyClick(view.composer.editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    view.composer.editor.setPlainText("Steered using the remapped key")
    qtbot.keyClick(view.composer.editor, Qt.Key.Key_Return)
    assert [row.steering for row in view.message_queue._rows] == [True, False]


def test_copy_message_to_other_composer_keeps_original_attachment_paths(qtbot, ui_artifacts, tmp_path, request) -> None:
    window, harness, _executor = _window(qtbot, ui_artifacts, tmp_path)
    clipboard = QApplication.clipboard()
    request.addfinalizer(clipboard.clear)
    path = tmp_path / "source.csv"
    path.write_text("a,b\n1,2", encoding="utf-8")
    missing = tmp_path / "moved.csv"
    harness.message_draft = Mock(return_value=MessageDraft(
        text="Use this data",
        following_ids=(),
        attachments=(
            MessageDraftAttachment(path.name, str(path), (42,)),
            MessageDraftAttachment(missing.name, str(missing), (43,)),
        ),
    ))
    view = window._thread_detail_view
    window._history_panel.open_thread(102)
    view.timeline.add_message("You", [], message_id=42, actions=True)
    bubble = view.timeline.message_bubbles_by_id[42]
    copy = next(button for button in bubble.findChildren(QToolButton)
                if button.accessibleIdentifier() == "chat.message.copy")
    original = copy.toolTip()
    qtbot.mouseClick(copy, Qt.MouseButton.LeftButton)
    assert clipboard.text() == "Use this data"
    assert copy.toolTip() != original and copy.accessibleName() == original
    qtbot.waitUntil(lambda: copy.toolTip() == original, timeout=2500)
    window._history_panel.open_thread(101)
    qtbot.keyClick(view.composer.editor, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    assert view.composer.editor.toPlainText() == "Use this data"
    assert view.composer.attached_files == [str(path), str(missing)]
    assert view.composer.attachment_states[str(path)].status is ComposerAttachmentStatus.READY
    assert view.composer.attachment_states[str(missing)].status is ComposerAttachmentStatus.FAILED


@pytest.mark.parametrize("following", [(), (43, 44)])
def test_edit_message_confirms_only_a_nonempty_suffix(qtbot, ui_artifacts, tmp_path, monkeypatch, following) -> None:
    window, harness, executor = _window(qtbot, ui_artifacts, tmp_path)
    harness.message_draft = Mock(return_value=MessageDraft("Original", following, ()))
    confirm = Mock(return_value=True)
    monkeypatch.setattr(chat_workspace, "confirm_action", confirm)
    view = window._thread_detail_view
    window._history_panel.open_thread(102)
    view.timeline.add_message("You", [], message_id=42, actions=True)
    bubble = view.timeline.message_bubbles_by_id[42]

    def save_edit():
        editor = next(widget for widget in QApplication.topLevelWidgets()
                      if isinstance(widget, UserMessageEditor) and widget.isVisible())
        editor.editor.setPlainText("Revised")
        save = next(button for button in editor.findChildren(QPushButton)
                    if button.accessibleIdentifier() == "chat.message-editor.save")
        save.click()

    QTimer.singleShot(0, save_edit)
    edit = next(button for button in bubble.findChildren(QToolButton)
                if button.accessibleIdentifier() == "chat.message.edit")
    qtbot.mouseClick(edit, Qt.MouseButton.LeftButton)
    submission = executor.submissions[0].submission
    assert submission.text == "Revised"
    assert submission.replacement.message_id == 42
    assert submission.replacement.confirmed_following_ids == following
    assert confirm.call_count == bool(following)


def test_main_window_routes_cross_conversation_task_results_into_results(qtbot: QtBot, ui_artifacts, tmp_path) -> None:
    from PySide6.QtWidgets import QTabBar
    from tests.support.ui_queries import find_control, find_controls
    from xenix.ui.results_view import ResultsView

    window, _harness, _executor = _window(qtbot, ui_artifacts, tmp_path)
    window._inspector._audit.list_outputs.return_value = []
    assert not find_controls(window, "main.header.audit")
    window._history_panel.open_thread(102)
    find_control(window, "workbench.inspect", QPushButton).click()
    tabs = find_control(window, "workbench.inspector.tabs", QTabBar)
    assert [tabs.tabText(index) for index in range(tabs.count())] == [
        window._inspector.tr(text) for text in ("Results", "Data", "Tasks")
    ]
    results = find_control(window, "workbench.results", ResultsView)
    assert results.isVisible() and results.window() is window
    jobs = find_control(window, "workbench.jobs", JobCenterView)
    tasks_tab = next(index for index in range(tabs.count()) if tabs.tabText(index) == window._inspector.tr("Tasks"))
    qtbot.mouseClick(tabs, Qt.MouseButton.LeftButton, pos=tabs.tabRect(tasks_tab).center())
    assert jobs.isVisible() and jobs.window() is window and not results.isVisible()
    jobs.output_requested.emit(103, 101)
    qtbot.waitUntil(lambda: any(call.args[0].thread_id == 101 and call.kwargs.get("task_id") == 103
                               for call in window._inspector._audit.list_outputs.call_args_list))
    assert window.conversation_thread_id == 101 and results.isVisible()


@pytest.mark.parametrize(("locale", "tasks_label"), [
    ("en_US", "Tasks"), ("zh_CN", "后台任务"), ("zh_TW", "背景工作"), ("ja_JP", "タスク"),
])
def test_inspector_tabs_fit_at_the_smallest_panel_width(qtbot, ui_artifacts, tmp_path, locale, tasks_label) -> None:
    from PySide6.QtCore import QTranslator
    from PySide6.QtWidgets import QTabBar
    from tests.support.ui_queries import find_control
    from xenix.i18n import translation_file_path

    translator = QTranslator()
    assert translator.load(str(translation_file_path(locale)))
    assert QApplication.installTranslator(translator)
    try:
        window, _harness, _executor = _window(qtbot, ui_artifacts, tmp_path)
        window._inspector._audit.list_outputs.return_value = []
        window.resize(1050, 730)
        find_control(window, "workbench.inspect", QPushButton).click()
        panel = window._inspector
        qtbot.waitUntil(lambda: window._splitter.sizes()[1] == panel.width())
        window._splitter.setSizes([window._splitter.width(), 0])
        tabs = find_control(panel, "workbench.inspector.tabs", QTabBar)
        qtbot.waitUntil(lambda: panel.width() == panel.minimumWidth())
        assert tabs.tabText(2) == tasks_label
        for index in range(3):
            tabs.setCurrentIndex(index)
            assert all(tabs.rect().contains(tabs.tabRect(tab)) for tab in range(3))
    finally:
        QApplication.removeTranslator(translator)


def test_new_analysis_closes_workspace_panel_and_keeps_global_tasks_reachable(
    qtbot: QtBot, ui_artifacts, tmp_path,
) -> None:
    from PySide6.QtWidgets import QTabBar, QWidget
    from tests.support.ui_queries import find_control

    window, _harness, _executor = _window(qtbot, ui_artifacts, tmp_path)
    window._inspector._audit.list_outputs.return_value = []
    header = find_control(window, "workbench.conversation.header", QWidget)
    inspect = find_control(window, "workbench.inspect", QPushButton)
    new = find_control(window, "main.history.new-thread", QPushButton)
    background = find_control(window, "workbench.background-tasks", QPushButton)
    tabs = find_control(window, "workbench.inspector.tabs", QTabBar)
    new.click()
    assert not header.isVisible() and not window._inspector.isVisible()
    window._history_panel.open_thread(101)
    assert header.isVisible() and inspect.isVisible()
    inspect.click()
    assert tabs.isVisible() and all(tabs.isTabVisible(index) for index in range(tabs.count()))
    new.click()
    assert not header.isVisible() and not window._inspector.isVisible()
    background.click()
    assert find_control(window, "workbench.jobs", JobCenterView).isVisible()
    assert not tabs.isVisible() and not header.isVisible()
    new.click()
    assert not window._inspector.isVisible() and not background.isChecked()


def test_opening_old_trial_thread_sends_with_current_default_model(qtbot: QtBot, ui_artifacts, tmp_path) -> None:
    from PySide6.QtWidgets import QComboBox, QPlainTextEdit, QPushButton
    from tests.support.ui_queries import find_control

    settings = LLMSettings(
        providers=[LLMProviderConfig(key="custom", models=["first", "preferred"])],
        default_fq_model_key="custom/preferred",
    )
    llm_service = LLMService(FrozenLLMSettingsSource(settings))
    window, harness, executor = _window(qtbot, ui_artifacts, tmp_path, llm_service=llm_service)
    harness.snapshots[102].thread.selected_fq_model_key = "custom/first"
    harness.snapshots[101].thread.selected_fq_model_key = "trial/old-model"
    picker = find_control(window, "chat.composer.model-picker", QComboBox)
    editor = find_control(window, "chat.composer.editor", QPlainTextEdit)
    send_button = find_control(window, "chat.composer.send-or-stop", QPushButton)

    window._history_panel.open_thread(102)
    assert picker.currentData() == "custom/first"
    window._thread_detail_view.set_selected_fq_model_key("custom/preferred")
    window._auxiliary_windows.settings_saved.emit()
    assert picker.currentData() == "custom/first"
    window._history_panel.open_thread(101)
    assert picker.currentData() == "custom/preferred"
    window._chat_workspace.sync_model_options()
    assert picker.currentData() == "custom/preferred"
    editor.setPlainText("Continue the analysis")
    qtbot.mouseClick(send_button, Qt.MouseButton.LeftButton)

    submission = executor.submissions[0].submission
    assert submission.thread_id == 101
    assert submission.fq_model_key == "custom/preferred"


def test_composer_model_switch_updates_thread_reverts_on_failure_and_keeps_pre_thread_choice(
    qtbot: QtBot, ui_artifacts, tmp_path,
) -> None:
    from PySide6.QtWidgets import QComboBox, QPlainTextEdit
    from tests.support.ui_queries import find_control

    settings = LLMSettings(
        providers=[
            LLMProviderConfig(key="alpha", models=["first", "second"]),
            LLMProviderConfig(key="beta", models=["other"]),
        ],
        default_fq_model_key="alpha/first",
    )
    llm_service = LLMService(FrozenLLMSettingsSource(settings))
    window, harness, executor = _window(qtbot, ui_artifacts, tmp_path, llm_service=llm_service)
    picker = find_control(window, "chat.composer.model-picker", QComboBox)
    editor = find_control(window, "chat.composer.editor", QPlainTextEdit)
    send_button = find_control(window, "chat.composer.send-or-stop", QPushButton)

    # Switch model on an open thread: persists via set_thread_model and submits selected model.
    beta_index = picker.findData("beta/other")
    assert beta_index >= 0
    picker.setCurrentIndex(beta_index)
    assert harness.set_thread_model.call_args.args == (102, "beta/other")
    assert picker.currentData() == "beta/other"

    editor.setPlainText("Use switched model")
    qtbot.mouseClick(send_button, Qt.MouseButton.LeftButton)
    active = executor.submissions[0]
    assert active.submission.fq_model_key == "beta/other"
    active.on_event(_snapshot_event(active, final=True))
    assert window.conversation_idle

    harness.set_thread_model.side_effect = ValidationError("Model switch rejected")
    second_index = picker.findData("alpha/second")
    picker.setCurrentIndex(second_index)
    assert harness.set_thread_model.call_args.args == (102, "alpha/second")
    assert picker.currentData() == "beta/other"

    # With no active thread, a pre-selected composer model survives a settings refresh.
    window._chat_workspace._select_conversation_thread(None)
    picker.setCurrentIndex(second_index)
    assert picker.currentData() == "alpha/second"
    window._chat_workspace.sync_model_options()
    assert picker.currentData() == "alpha/second"


def test_pre_ack_failure_preserves_composer_for_retry(qtbot: QtBot, ui_artifacts, tmp_path) -> None:
    window, _harness, executor = _window(qtbot, ui_artifacts, tmp_path)
    view = window._thread_detail_view
    attachment = tmp_path / "input.csv"

    _submit(view, "Retry this", attachment)
    recorded = executor.submissions[0]
    recorded.on_event(
        AgentHarnessStreamEvent(
            kind="attachment_import",
            client_submission_id=recorded.submission.client_submission_id,
            attachment_import=AttachmentImportProgress(0, AttachmentImportStatus.FAILED),
        )
    )
    recorded.on_failure(recorded.submission.client_submission_id, RuntimeError("import failed"))

    assert view.composer.editor.toPlainText() == "Retry this"
    assert view.composer.attached_files == [str(attachment.resolve())]
    assert view.composer.attachment_states[str(attachment.resolve())].status is ComposerAttachmentStatus.FAILED
    assert view.composer.editor.isEnabled()
    assert window.conversation_idle


def test_acknowledged_failure_reloads_canonical_without_restoring_input(qtbot: QtBot, ui_artifacts, tmp_path) -> None:
    window, harness, executor = _window(qtbot, ui_artifacts, tmp_path)
    view = window._thread_detail_view
    attachment = tmp_path / "input.csv"
    _submit(view, "Committed", attachment)
    recorded = executor.submissions[0]
    appended = _snapshot(102, "Thread A", [_text_event(901, "Committed")])
    recorded.on_event(
        AgentHarnessStreamEvent(
            kind="snapshot",
            thread_id=102,
            client_submission_id=recorded.submission.client_submission_id,
            snapshot=appended,
        )
    )
    recorded.on_failure(recorded.submission.client_submission_id, RuntimeError("sampling failed"))

    assert view.composer.editor.toPlainText() == ""
    assert view.composer.attached_files == []
    assert harness.get_thread_snapshot.call_args.args == (102,)
    assert 1102 in view.timeline.message_bubbles_by_id
    assert "append" not in view.timeline.message_bubbles_by_id
    assert window.conversation_idle


def test_history_switch_clears_preparing_turn_and_old_callbacks_cannot_mutate_new_view(
    qtbot: QtBot, ui_artifacts, tmp_path
) -> None:
    window, harness, executor = _window(qtbot, ui_artifacts, tmp_path)
    view = window._thread_detail_view
    _submit(view, "Old turn")
    old = executor.submissions[0]

    window._history_panel.open_thread(101)
    assert window.conversation_thread_id == 101
    assert window.conversation_idle
    assert view.composer.editor.isEnabled()

    _submit(view, "New turn")
    new = executor.submissions[1]
    harness.get_thread_snapshot.reset_mock()
    old.on_event(
        AgentHarnessStreamEvent(
            kind="snapshot",
            thread_id=102,
            client_submission_id=old.submission.client_submission_id,
            snapshot=_snapshot(102, "Thread A", [_text_event(902, "OLD")]),
            is_final=True,
        )
    )
    old.on_failure(old.submission.client_submission_id, RuntimeError("old failure"))

    assert window.conversation_thread_id == 101
    assert len(executor.submissions) == 2
    assert not window.conversation_idle
    assert view.composer.editor.toPlainText() == "New turn"
    assert new.submission.thread_id == 101
    assert harness.get_thread_snapshot.call_count == 0


@pytest.mark.parametrize("thinking_started", [False, True])
def test_stop_ignores_live_callbacks_but_final_snapshot_unlocks_composer(
    qtbot: QtBot, ui_artifacts, tmp_path, thinking_started: bool,
) -> None:
    window, harness, executor = _window(qtbot, ui_artifacts, tmp_path)
    view = window._thread_detail_view
    _submit(view, "Stop after append")
    recorded = executor.submissions[0]
    submission_id = recorded.submission.client_submission_id
    appended = _snapshot(102, "Thread A", [_text_event(901, "Stop after append")])
    recorded.on_event(
        AgentHarnessStreamEvent(
            kind="snapshot",
            thread_id=102,
            client_submission_id=submission_id,
            snapshot=appended,
        )
    )
    thinking = AgentHarnessStreamEvent(
        kind="thinking",
        thread_id=102,
        client_submission_id=submission_id,
        pending_message_id=103,
        chatbot_event=build_thinking_chatbot_event(
            pending_message_id=103,
            status=ChatbotEventStatus.IN_PROGRESS,
        ),
    )
    if thinking_started:
        recorded.on_event(thinking)
    view.stop_requested.emit()
    harness.pause_thread.assert_called_once_with(102)
    recorded.on_event(thinking)
    assert not view.composer.running

    recorded.on_event(
        AgentHarnessStreamEvent(
            kind="snapshot",
            thread_id=102,
            client_submission_id=submission_id,
            snapshot=_snapshot(102, "Thread A", [_text_event(903, "Final")]),
            is_final=True,
        )
    )
    assert window.conversation_idle
    assert view.composer.editor.isEnabled()
    assert not view.composer.running
    assert 903 in view.timeline.message_bubbles_by_id


def test_ack_then_direct_final_snapshot_unlocks_composer(qtbot: QtBot, ui_artifacts, tmp_path) -> None:
    window, _harness, executor = _window(qtbot, ui_artifacts, tmp_path)
    view = window._thread_detail_view
    _submit(view, "No live event")
    recorded = executor.submissions[0]
    submission_id = recorded.submission.client_submission_id
    recorded.on_event(
        AgentHarnessStreamEvent(
            kind="snapshot",
            thread_id=102,
            client_submission_id=submission_id,
            snapshot=_snapshot(102, "Thread A", [_text_event(901, "No live event")]),
        )
    )
    recorded.on_event(
        AgentHarnessStreamEvent(
            kind="snapshot",
            thread_id=102,
            client_submission_id=submission_id,
            snapshot=_snapshot(102, "Thread A", [_text_event(903, "Done")]),
            is_final=True,
        )
    )

    assert window.conversation_idle
    assert view.composer.editor.isEnabled()
    assert not view.composer.running


def test_close_shuts_executor_and_late_callbacks_do_not_change_view(qtbot: QtBot, ui_artifacts, tmp_path) -> None:
    window, _harness, executor = _window(qtbot, ui_artifacts, tmp_path)
    view = window._thread_detail_view
    _submit(view, "Closing")
    recorded = executor.submissions[0]
    rendered_ids = set(view.timeline.message_bubbles_by_id)
    window.close()
    recorded.on_event(
        AgentHarnessStreamEvent(
            kind="snapshot",
            thread_id=102,
            client_submission_id=recorded.submission.client_submission_id,
            snapshot=_snapshot(102, "Thread A", [_text_event(904, "late")]),
            is_final=True,
        )
    )
    recorded.on_failure(recorded.submission.client_submission_id, RuntimeError("late failure"))

    assert executor.shutdown_calls == 1
    assert view.composer.editor.toPlainText() == "Closing"
    assert set(view.timeline.message_bubbles_by_id) == rendered_ids
    assert window.conversation_idle
