from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QEnterEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QListWidgetItem, QMenu, QPushButton
from pytestqt.qtbot import QtBot
from shiboken6 import isValid

from tests.support.ui_queries import find_control
from xenix.ui.history import HistoryPanel, HistoryThreadSummary
from xenix.ui.history import panel as history_panel, title_generation
from xenix.ui.semantic_identity import item_reference


class _Port:
    def __init__(self) -> None:
        self.threads = [HistoryThreadSummary(102, "Alpha"), HistoryThreadSummary(101, None)]
        self.deleted: list[int] = []
        self.renamed: list[tuple[int, str | None]] = []
        self.reordered: list[tuple[int, int | None, int | None]] = []
        self.list_calls = 0

    def list_threads(self) -> Sequence[HistoryThreadSummary]:
        self.list_calls += 1
        return tuple(self.threads)

    def rename_thread(self, thread_id: int, title: str | None) -> HistoryThreadSummary:
        self.renamed.append((thread_id, title))
        summary = HistoryThreadSummary(thread_id, title)
        self.threads = [summary if thread.id == thread_id else thread for thread in self.threads]
        return summary
    def move_thread_to_project(self, thread_id: int, project_id: int | None) -> None:
        self.threads = [
            replace(thread, project_id=project_id) if thread.id == thread_id else thread for thread in self.threads
        ]
    def set_thread_pinned(self, thread_id: int, pinned: bool) -> None:
        self.threads = [replace(thread, pinned=pinned) if thread.id == thread_id else thread for thread in self.threads]
        # Like the service: pinned conversations lead the list.
        self.threads.sort(key=lambda thread: not thread.pinned)
    def reorder_thread(self, thread_id: int, *, above_id: int | None, below_id: int | None) -> None:
        self.reordered.append((thread_id, above_id, below_id))
        moved = next(thread for thread in self.threads if thread.id == thread_id)
        rest = [thread for thread in self.threads if thread.id != thread_id]
        index = next((i + 1 for i, thread in enumerate(rest) if thread.id == above_id), None)
        if index is None:
            index = next((i for i, thread in enumerate(rest) if thread.id == below_id), len(rest))
        self.threads = [*rest[:index], moved, *rest[index:]]
    def mark_thread_read(self, thread_id: int) -> None:
        self.threads = [replace(thread, unread=False) if thread.id == thread_id else thread for thread in self.threads]
    def record_turn_outcome(self, thread_id: int, *, failed: bool, unread: bool) -> None:
        self.threads = [
            replace(thread, failed=failed, unread=thread.unread or unread) if thread.id == thread_id else thread
            for thread in self.threads
        ]
    def delete_thread(self, thread_id: int) -> None:
        self.deleted.append(thread_id)
        self.threads = [thread for thread in self.threads if thread.id != thread_id]
    def has_title_provider(self) -> bool: return True
    def generate_thread_title(self, thread_id: int) -> str: return "Generated"


def test_rows_expose_static_and_repeated_semantic_identity(qtbot: QtBot) -> None:
    panel = HistoryPanel(_Port(), is_thread_running=lambda _id: False)
    qtbot.addWidget(panel)
    panel.refresh()
    assert panel.first_thread_id == 102
    assert panel._list.objectName() == "historyList"
    assert panel._list.accessibleIdentifier() == "main.history.thread-list"
    assert _row_ids(panel) == ["Projects", "Conversations", 102, 101]
    rows = panel._list.findChildren(type(panel._list.itemWidget(panel._list.item(2))))
    assert {item_reference(row) for row in rows} == {"102", "101"}
    assert all(row.accessibleIdentifier() == "main.history.thread-item" for row in rows)


def test_open_and_refresh_preserve_only_existing_selection(qtbot: QtBot) -> None:
    port = _Port()
    panel = HistoryPanel(port, is_thread_running=lambda _id: False)
    qtbot.addWidget(panel)
    panel.refresh()
    with qtbot.waitSignal(panel.thread_open_requested) as signal:
        panel.open_thread(101)
    assert signal.args == [101]
    assert panel.selected_thread_id == 101
    port.threads = [port.threads[0]]
    panel.refresh()
    assert panel.selected_thread_id is None


def test_row_overlay_keeps_list_clickable(qtbot: QtBot) -> None:
    panel = HistoryPanel(_Port(), is_thread_running=lambda _id: False)
    qtbot.addWidget(panel)
    panel.refresh()
    panel.show()
    item = panel._list.item(3)
    with qtbot.waitSignal(panel.thread_open_requested) as signal:
        QTest.mouseClick(panel._list.viewport(), Qt.MouseButton.LeftButton, pos=panel._list.visualItemRect(item).center())
    assert signal.args == [101]


def test_project_actions_reveal_on_their_row_or_when_focused(qtbot: QtBot) -> None:
    port = _Port()
    port.move_thread_to_project(102, 10)
    panel = HistoryPanel(port, is_thread_running=lambda _id: False)
    qtbot.addWidget(panel)
    panel.set_projects({10: "Retail"})
    panel.refresh()
    panel.show()
    panel.activateWindow()
    qtbot.waitUntil(panel.isActiveWindow)

    assert _row_ids(panel) == ["Projects", "Retail", 102, "No project", 101]
    heading = panel._list.itemWidget(panel._list.item(3))
    assert isinstance(heading, QLabel) and heading.text() == "No project"
    # "Projects" is the first list heading: same type as "No project", and no navigation icon.
    projects = panel._projects_button
    assert projects is not None and projects.icon().isNull()
    assert heading.font().pointSizeF() == projects.font().pointSizeF()

    create_project = find_control(panel, "workbench.navigation.create-project", QPushButton)
    project_row = panel._list.itemWidget(panel._list.item(1))
    assert project_row is not None
    start_analysis = find_control(project_row, "main.history.project-new-analysis", QPushButton)
    for action, signal in (
        (create_project, panel.create_project_requested), (start_analysis, panel.project_analysis_requested),
    ):
        row = action.parentWidget()
        assert row is not None
        QApplication.sendEvent(row, QEvent(QEvent.Type.Leave))
        assert action.icon().isNull()
        bounds = action.geometry()
        QApplication.sendEvent(row, QEnterEvent(QPointF(), QPointF(), QPointF()))
        assert not action.icon().isNull() and action.geometry() == bounds
        QApplication.sendEvent(row, QEvent(QEvent.Type.Leave))
        assert action.icon().isNull()
        action.setFocus(Qt.FocusReason.TabFocusReason)
        assert not action.icon().isNull()
        with qtbot.waitSignal(signal):
            QTest.keyClick(action, Qt.Key.Key_Space)
        panel._new_button.setFocus()
        assert action.icon().isNull()

    panel.set_projects_active(True, project_id=10)
    assert panel._list.selectedItems() == [panel._list.item(1)]


class _PendingTitle:
    def __call__(
        self, thread_id: int, succeeded: Callable[[str], None], failed: Callable[[Exception], None],
    ) -> None:
        self.succeeded = succeeded

    def complete(self, title: str) -> None:
        with ThreadPoolExecutor(max_workers=1) as worker:
            worker.submit(self.succeeded, title).result(timeout=5)
        # Deliver the cross-thread signal, then any work the receiver queued.
        QApplication.sendPostedEvents(None, QEvent.Type.MetaCall)
        QApplication.processEvents()


@pytest.fixture
def pending_title(monkeypatch: pytest.MonkeyPatch) -> _PendingTitle:
    monkeypatch.setattr(title_generation, "prompt_text", lambda *args, text: (text, True))
    return _PendingTitle()


def test_current_title_completion_applies_once(qtbot: QtBot, pending_title: _PendingTitle) -> None:
    port = _Port()
    panel = HistoryPanel(port, is_thread_running=lambda _id: False, title_executor=pending_title)
    qtbot.addWidget(panel)
    panel.refresh()
    panel._title_generation.start(102)
    pending_title.complete("Current")
    assert port.renamed == [(102, "Current")]


def test_late_title_completion_after_shutdown_has_no_service_effect(qtbot: QtBot, pending_title: _PendingTitle) -> None:
    port = _Port()
    panel = HistoryPanel(port, is_thread_running=lambda _id: False, title_executor=pending_title)
    qtbot.addWidget(panel)
    panel.refresh()
    panel._title_generation.start(102)
    panel.shutdown()
    pending_title.complete("Late")
    assert port.renamed == []


def test_delete_invalidates_late_title_completion(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, pending_title: _PendingTitle,
) -> None:
    port = _Port()
    panel = HistoryPanel(port, is_thread_running=lambda _id: False, title_executor=pending_title)
    qtbot.addWidget(panel)
    panel.refresh()
    panel._title_generation.start(102)
    monkeypatch.setattr(history_panel, "confirm_action", lambda *_args, **_kwargs: True)
    panel._delete(102)
    pending_title.complete("Late")
    assert port.deleted == [102]
    assert port.renamed == []


def test_true_cpp_deletion_ignores_late_title_callback(qapp: QApplication, pending_title: _PendingTitle) -> None:
    panel = HistoryPanel(_Port(), is_thread_running=lambda _id: False, title_executor=pending_title)
    panel.refresh()
    panel._title_generation.start(102)
    panel.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not isValid(panel)
    pending_title.complete("Late")


def test_retranslate_does_not_query_port(qtbot: QtBot) -> None:
    port = _Port()
    panel = HistoryPanel(port, is_thread_running=lambda _id: False)
    qtbot.addWidget(panel)
    panel.refresh()
    calls = port.list_calls
    panel.retranslate_ui()
    assert port.list_calls == calls


def test_running_thread_delete_is_guarded_before_confirmation(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    port = _Port()
    panel = HistoryPanel(port, is_thread_running=lambda thread_id: thread_id == 102)
    qtbot.addWidget(panel)
    panel.refresh()
    messages: list[str] = []
    monkeypatch.setattr(history_panel, "show_message", lambda *_args: messages.append("blocked"))
    panel._delete(102)
    assert messages == ["blocked"]
    assert port.deleted == []


def test_delete_port_exception_shows_warning_and_keeps_thread(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    class RaisingPort(_Port):
        def delete_thread(self, thread_id: int) -> None:
            raise RuntimeError("thread is still running")

    port = RaisingPort()
    panel = HistoryPanel(port, is_thread_running=lambda _id: False)
    qtbot.addWidget(panel)
    panel.refresh()
    warnings: list[str] = []
    monkeypatch.setattr(history_panel, "show_message", lambda *_args: warnings.append("warned"))
    monkeypatch.setattr(history_panel, "confirm_action", lambda *_args, **_kwargs: True)

    panel._delete(102)

    assert warnings == ["warned"]
    assert 102 in panel._threads
    assert port.deleted == []


def test_rename_port_exception_shows_warning(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    class RaisingPort(_Port):
        def rename_thread(self, thread_id: int, title: str | None) -> HistoryThreadSummary:
            raise RuntimeError("rename failed")

    port = RaisingPort()
    panel = HistoryPanel(port, is_thread_running=lambda _id: False)
    qtbot.addWidget(panel)
    panel.refresh()
    warnings: list[str] = []
    monkeypatch.setattr(history_panel, "show_message", lambda *_args: warnings.append("warned"))
    monkeypatch.setattr(history_panel, "prompt_text", lambda *_args, **_kwargs: ("New title", True))

    panel._rename(102)

    assert warnings == ["warned"]
    assert port.renamed == []


def _row_ids(panel: HistoryPanel) -> list[object]:
    rows: list[object] = []
    for index in range(panel._list.count()):
        item = panel._list.item(index)
        rows.append(item.data(Qt.ItemDataRole.UserRole) or item.data(Qt.ItemDataRole.AccessibleTextRole))
    return rows


def test_pinned_conversations_lead_under_their_own_heading(qtbot: QtBot) -> None:
    port = _Port()
    port.threads.append(HistoryThreadSummary(100, "Gamma"))
    panel = HistoryPanel(port, is_thread_running=lambda _id: False)
    qtbot.addWidget(panel)
    panel.refresh()
    assert _row_ids(panel) == ["Projects", "Conversations", 102, 101, 100]

    panel._set_pinned(100, True)

    # Pins lead the whole list, above the projects.
    assert _row_ids(panel) == ["Pinned", 100, "Projects", "Conversations", 102, 101]


def test_dropping_a_conversation_reorders_and_pins_by_section(qtbot: QtBot) -> None:
    port = _Port()
    port.threads.append(HistoryThreadSummary(100, "Gamma"))
    panel = HistoryPanel(port, is_thread_running=lambda _id: False)
    qtbot.addWidget(panel)
    panel.refresh()

    # Drop Gamma at the top of the conversations, under their heading.
    panel._drop_thread(100, 2)
    assert port.reordered == [(100, None, 102)]
    assert _row_ids(panel) == ["Projects", "Conversations", 100, 102, 101]

    panel._set_pinned(102, True)
    assert _row_ids(panel) == ["Pinned", 102, "Projects", "Conversations", 100, 101]
    # Dropping just under the pinned row pins the dragged conversation after it.
    panel._drop_thread(101, 2)
    assert [thread.id for thread in port.threads if thread.pinned] == [102, 101]
    assert port.reordered == [(100, None, 102), (101, 102, None)]


def test_dropping_into_a_project_moves_the_conversation(qtbot: QtBot) -> None:
    port = _Port()
    panel = HistoryPanel(port, is_thread_running=lambda _id: False)
    qtbot.addWidget(panel)
    panel.set_projects({10: "Retail"})
    panel.refresh()
    moved: list[tuple[object, object]] = []
    panel.thread_project_changed.connect(lambda thread_id, project_id: moved.append((thread_id, project_id)))

    assert _row_ids(panel) == ["Projects", "Retail", "No project", 102, 101]
    panel._drop_thread(101, 2)

    assert moved == [(101, 10)]
    assert next(thread for thread in port.threads if thread.id == 101).project_id == 10


def test_move_to_project_is_offered_without_projects_and_can_create_one(qtbot: QtBot) -> None:
    panel = HistoryPanel(_Port(), is_thread_running=lambda _id: False)
    qtbot.addWidget(panel)
    panel.refresh()

    menu, handlers = panel._thread_menu(102)

    assert [action.text() for action in menu.actions() if action.text()][:2] == ["Pin", "Rename"]
    move = next(action for action in menu.actions() if action.text() == "Move to project")
    submenu = move.menu()
    assert isinstance(submenu, QMenu) and [action.text() for action in submenu.actions()] == ["Create project..."]
    with qtbot.waitSignal(panel.create_project_for_thread_requested) as signal:
        handlers[submenu.actions()[0]]()
    assert signal.args == [102]
    menu.deleteLater()


def test_rows_show_one_mark_at_the_right_end_and_failure_outranks_unread(qtbot: QtBot) -> None:
    port = _Port()
    long_title = "A very long conversation title " * 6
    port.threads = [
        HistoryThreadSummary(103, long_title, unread=True, failed=True),
        HistoryThreadSummary(102, long_title, unread=True),
        HistoryThreadSummary(101, long_title),
    ]
    panel = HistoryPanel(port, is_thread_running=lambda _id: False)
    qtbot.addWidget(panel)
    panel.resize(260, 500)
    panel.refresh()
    panel.show()
    qtbot.waitExposed(panel)

    def parts(thread_id: int) -> tuple[QListWidgetItem, QLabel, QLabel]:
        item = next(
            panel._list.item(index) for index in range(panel._list.count())
            if panel._list.item(index).data(Qt.ItemDataRole.UserRole) == thread_id
        )
        title, mark = panel._list.itemWidget(item).findChildren(QLabel)
        return item, title, mark

    failed_item, _, failed_mark = parts(103)
    unread_item, unread_title, unread_mark = parts(102)
    _, read_title, read_mark = parts(101)
    assert failed_mark.width() == 14 and not failed_mark.pixmap().isNull()
    assert "failed" in failed_item.toolTip()
    assert unread_mark.width() == 6 and unread_mark.isVisible()
    assert unread_item.toolTip() == long_title
    assert read_mark.isHidden()
    row = unread_mark.parentWidget()
    assert row is not None
    assert unread_mark.geometry().right() == row.contentsRect().right()
    assert abs(unread_mark.geometry().center().y() - row.rect().center().y()) <= 1
    assert unread_title.width() < read_title.width()
    assert unread_title.geometry().right() < unread_mark.geometry().left()

    panel.mark_read(102)
    assert unread_mark.isHidden()
    assert not port.threads[1].unread
    panel.record_turn_outcome(103, failed=False, unread=False)
    assert parts(103)[2].width() == 6


def test_working_mark_follows_the_answer_and_outranks_other_marks(qtbot: QtBot) -> None:
    port = _Port()
    port.threads = [replace(port.threads[0], unread=True, failed=True), port.threads[1]]
    running: set[int] = {102}
    panel = HistoryPanel(port, is_thread_running=lambda thread_id: thread_id in running)
    qtbot.addWidget(panel)
    panel.refresh()
    item = next(panel._list.item(i) for i in range(panel._list.count()) if panel._thread_id(panel._list.item(i)) == 102)
    assert item.data(Qt.ItemDataRole.AccessibleDescriptionRole) == "Working"
    running.clear()
    panel.sync_running()
    assert item.data(Qt.ItemDataRole.AccessibleDescriptionRole) == "The last reply failed"
