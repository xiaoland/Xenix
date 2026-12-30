from __future__ import annotations

from unittest.mock import ANY, Mock, call

import pytest
from PySide6.QtCore import QEvent, QTimer, Qt
from PySide6.QtWidgets import QApplication, QPushButton, QToolButton, QWidget
from pytestqt.qtbot import QtBot

from xenix.exceptions import ValidationError
from xenix.services.agent import (
    AttachmentImportEvent,
    LiveChatEvent,
    AttachmentImportProgress,
    AttachmentImportStatus,
)
from xenix.ui.chatbot import ComposerAttachmentStatus
from xenix.ui import conversation_messages
from xenix.services.agent.chatbot_events import (
    ChatbotEventStatus,
    build_thinking_chatbot_event,
)
from xenix.services.agent.contracts import MessageDraft, MessageDraftAttachment
from xenix.services.audit_contracts import OutputFilter, ThreadScope
from xenix.services.llm import FrozenLLMSettingsSource, LLMProviderConfig, LLMService, LLMSettings, LLMSettingsService
from xenix.ui.conversation.message_editor import UserMessageEditor
from xenix.ui.conversation.shortcuts import ConversationShortcuts
from xenix.ui.job_center import JobCenterView


from .main_window_fixture import _window, _text_event, _snapshot, _submit, _turn_snapshot, _snapshot_event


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


def test_each_finished_turn_reads_the_account_balance_again(qtbot, ui_artifacts, tmp_path) -> None:
    from PySide6.QtWidgets import QPushButton

    from xenix.ui.main_window import WorkbenchAccount

    refreshed: list[bool] = []
    account = WorkbenchAccount(QPushButton(), lambda _owner: True, turn_finished=lambda: refreshed.append(True))
    window, _harness, executor = _window(qtbot, ui_artifacts, tmp_path, account=account)
    view = window._thread_detail_view
    view.composer.editor.setPlainText("How did lunch sell?")
    qtbot.keyClick(view.composer.editor, Qt.Key.Key_Return)
    active = executor.submissions[0]
    active.on_event(_snapshot_event(active, final=False))
    assert refreshed == []
    active.on_event(_snapshot_event(active, final=True))
    assert refreshed == [True]


def test_chat_shortcuts_can_be_reassigned(qtbot, ui_artifacts, tmp_path) -> None:
    window, _harness, executor = _window(qtbot, ui_artifacts, tmp_path)
    view = window._thread_detail_view
    window._history_panel.open_thread(102)
    _submit(view, "Active")
    active = executor.submissions[0]
    active.on_event(_snapshot_event(active, final=False))

    view.composer.set_conversation_shortcuts(ConversationShortcuts(send="Ctrl+Return", alternate="Return"))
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


def test_answer_actions_start_at_the_answer_edge_and_user_actions_end_at_the_bubble(
    qtbot, ui_artifacts, tmp_path,
) -> None:
    window, _harness, _executor = _window(qtbot, ui_artifacts, tmp_path)
    view = window._thread_detail_view
    window._history_panel.open_thread(102)
    view.timeline.add_message("You", [], message_id=42, actions=True)
    view.timeline.add_message("Assistant", [], message_id=43, actions=True)
    for message_id, leading in ((42, False), (43, True)):
        bubble = view.timeline.message_bubbles_by_id[message_id]
        copy = next(button for button in bubble.findChildren(QToolButton)
                    if button.accessibleIdentifier() == "chat.message.copy")
        qtbot.waitUntil(lambda bubble=bubble: bubble.width() > 200)
        x = copy.mapTo(bubble, copy.rect().topLeft()).x()
        assert (x < bubble.width() // 2) is leading


def test_turn_usage_sits_beside_the_answer_copy_action(qtbot, ui_artifacts, tmp_path) -> None:
    from xenix.services.agent.chatbot_events import ChatbotEvent, ChatbotEventAuthor, ChatbotEventKind
    from xenix.ui.conversation.widgets import UsageOverviewItem

    window, _harness, _executor = _window(qtbot, ui_artifacts, tmp_path)
    view = window._thread_detail_view
    window._history_panel.open_thread(102)
    view.timeline.add_message("Assistant", [], message_id=43, actions=True)
    usage = view.timeline.add_event(ChatbotEvent(
        id="usage-43", kind=ChatbotEventKind.USAGE, author=ChatbotEventAuthor.ASSISTANT,
        usage_payload={"input_tokens": 1200, "output_tokens": 80, "total_tokens": 1280},
    ))
    bubble = view.timeline.message_bubbles_by_id[43]
    copy = next(button for button in bubble.findChildren(QToolButton)
                if button.accessibleIdentifier() == "chat.message.copy")
    assert isinstance(usage, UsageOverviewItem) and bubble.isAncestorOf(usage)
    qtbot.waitUntil(lambda: usage.isVisible() and usage.height() > 0)
    copy_mid = copy.mapTo(bubble, copy.rect().center()).y()
    usage_mid = usage.mapTo(bubble, usage.rect().center()).y()
    assert abs(copy_mid - usage_mid) <= 4
    assert usage.mapTo(bubble, usage.rect().topLeft()).x() > copy.mapTo(bubble, copy.rect().topRight()).x()


def test_long_conversation_leaves_no_blank_space_under_the_last_message(qtbot, ui_artifacts, tmp_path) -> None:
    from xenix.services.agent.chatbot_events import ChatbotEvent, ChatbotEventAuthor, ChatbotEventKind

    from xenix.ui.conversation.work_process import WorkProcess

    window, _harness, _executor = _window(qtbot, ui_artifacts, tmp_path)
    view = window._thread_detail_view
    window._history_panel.open_thread(102)
    timeline = view.timeline
    # Each one-line tool summary wraps to two lines at its minimum width; that minimum
    # must not add up to blank space at the end of the column.
    for index in range(24):
        timeline.add_event(ChatbotEvent(
            id=f"tool-{index}", kind=ChatbotEventKind.TOOL, author=ChatbotEventAuthor.TOOL,
            summary="Read the uploaded customer table and profile every column",
        ))
    timeline.add_message("Assistant", [], message_id=43, actions=True)
    group = timeline.findChild(WorkProcess)
    assert not group._toggle.isChecked()
    group._toggle.click()
    container = timeline._message_container
    qtbot.waitUntil(lambda: container.height() > timeline._scroll.viewport().height())
    QApplication.processEvents()
    assert container.height() == container.heightForWidth(container.width())


@pytest.mark.parametrize("following", [(), (43, 44)])
def test_edit_message_confirms_only_a_nonempty_suffix(qtbot, ui_artifacts, tmp_path, monkeypatch, following) -> None:
    window, harness, executor = _window(qtbot, ui_artifacts, tmp_path)
    harness.message_draft = Mock(return_value=MessageDraft("Original", following, ()))
    confirm = Mock(return_value=True)
    monkeypatch.setattr(conversation_messages, "confirm_action", confirm)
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

    audit = Mock(list_outputs=Mock(return_value=[]))
    window, _harness, _executor = _window(qtbot, ui_artifacts, tmp_path, audit=audit)
    assert not find_controls(window, "main.header.audit", QWidget)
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
    task_results = call(ThreadScope(101), filters=OutputFilter(task_id=103), limit=ANY)
    qtbot.waitUntil(lambda: task_results in audit.list_outputs.call_args_list)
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


def test_opening_the_side_panel_fits_a_small_window(qtbot, ui_artifacts, tmp_path) -> None:
    """The hidden Projects page must not widen the conversation column past what a small window holds."""
    from tests.support.ui_queries import find_control

    window, _harness, _executor = _window(qtbot, ui_artifacts, tmp_path)
    window.resize(1050, 730)
    find_control(window, "workbench.inspect", QPushButton).click()
    qtbot.waitUntil(window._inspector.isVisible)
    window.resize(800, 730)
    qtbot.waitUntil(lambda: window.width() == window.minimumSizeHint().width())
    assert window.minimumSizeHint().width() <= 840


def test_new_analysis_closes_workspace_panel_and_keeps_global_tasks_reachable(
    qtbot: QtBot, ui_artifacts, tmp_path,
) -> None:
    from PySide6.QtWidgets import QTabBar
    from tests.support.ui_queries import find_control

    window, _harness, _executor = _window(qtbot, ui_artifacts, tmp_path)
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
        AttachmentImportEvent(
            thread_id=102,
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
        _turn_snapshot(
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
        _turn_snapshot(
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
        _turn_snapshot(
            client_submission_id=submission_id,
            snapshot=appended,
        )
    )
    thinking = LiveChatEvent(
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
        _turn_snapshot(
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
        _turn_snapshot(
            client_submission_id=submission_id,
            snapshot=_snapshot(102, "Thread A", [_text_event(901, "No live event")]),
        )
    )
    recorded.on_event(
        _turn_snapshot(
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
        _turn_snapshot(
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


def test_turns_finishing_out_of_view_mark_unread_and_failures_until_a_later_success(
    qtbot: QtBot, ui_artifacts, tmp_path
) -> None:
    window, harness, executor = _window(qtbot, ui_artifacts, tmp_path)
    view = window._thread_detail_view
    first, second = harness.threads

    _submit(view, "Fails in the background")
    failing = executor.submissions[0]
    window._history_panel.open_thread(101)
    failing.on_failure(failing.submission.client_submission_id, RuntimeError("sampling failed"))
    assert (first.unread, first.last_turn_failed) == (True, True)

    window._history_panel.open_thread(102)
    assert (first.unread, first.last_turn_failed) == (False, True)

    _submit(view, "Succeeds while open")
    open_turn = executor.submissions[-1]
    open_turn.on_event(_turn_snapshot(
        client_submission_id=open_turn.submission.client_submission_id,
        snapshot=_snapshot(102, "Thread A"), is_final=True,
    ))
    assert (first.unread, first.last_turn_failed) == (False, False)

    window._history_panel.open_thread(101)
    _submit(view, "Finishes behind Projects")
    hidden = executor.submissions[-1]
    window._show_projects()
    hidden.on_event(_turn_snapshot(
        client_submission_id=hidden.submission.client_submission_id,
        snapshot=_snapshot(101, "Thread B"), is_final=True,
    ))
    assert (second.unread, second.last_turn_failed) == (True, False)


def test_a_stopped_turn_is_neither_failed_nor_unread(qtbot: QtBot, ui_artifacts, tmp_path) -> None:
    window, harness, executor = _window(qtbot, ui_artifacts, tmp_path)
    view = window._thread_detail_view
    _submit(view, "Stop me")
    stopped = executor.submissions[0]
    stopped.on_event(_turn_snapshot(
        client_submission_id=stopped.submission.client_submission_id, snapshot=_snapshot(102, "Thread A"),
    ))
    view.stop_requested.emit()
    window._history_panel.open_thread(101)
    stopped.on_failure(stopped.submission.client_submission_id, RuntimeError("stream closed"))

    assert (harness.threads[0].unread, harness.threads[0].last_turn_failed) == (False, False)
