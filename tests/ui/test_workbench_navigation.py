from __future__ import annotations


import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QFrame, QLineEdit, QListWidget, QPushButton, QSplitterHandle



from .main_window_fixture import _window


@pytest.mark.parametrize("focus_list", [False, True])
def test_analysis_search_opens_under_its_button_and_supports_keyboard_navigation(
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
    assert dropdown.isVisible() and dropdown.windowType() == Qt.WindowType.Popup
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
    qtbot.mouseClick(dropdown, Qt.MouseButton.LeftButton, pos=QPoint(-20, -20))
    qtbot.waitUntil(dropdown.isHidden)


def test_search_filtering_keeps_the_selection_and_the_opener_toggles(qtbot, ui_artifacts, tmp_path):
    from xenix.ui.analysis_search import SearchEntry

    window, _, _ = _window(qtbot, ui_artifacts, tmp_path)
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    search = window._search
    field, listing = search._query, search._listing
    entries = [SearchEntry("thread", i, f"Sales {i}") for i in range(10)]
    entries.insert(0, SearchEntry("project", 1, "Orders"))
    search.reveal(entries)
    assert field.hasFocus()
    top = field.mapToGlobal(QPoint())
    qtbot.keyClick(field, Qt.Key.Key_Up)
    assert listing.currentRow() == 10
    field.setText("sales")
    assert listing.currentRow() == 9 and listing.currentItem().text() == "Sales 9"
    field.setText("sales 9")
    assert listing.count() == 1 and listing.currentRow() == 0
    field.setText("nothing")
    assert search._empty.isVisible() and not listing.count()
    qtbot.keyClick(field, Qt.Key.Key_Return)
    assert field.hasFocus() and search.isVisible()
    field.clear()
    assert listing.count() == len(entries) and field.mapToGlobal(QPoint()) == top
    window._find_button.click()
    assert search.isHidden()


@pytest.mark.parametrize("opener", ["_inspect_button", "_tasks_button"])
def test_inspector_shows_and_hides_in_one_step(qtbot, ui_artifacts, tmp_path, opener) -> None:
    window, _, _ = _window(qtbot, ui_artifacts, tmp_path)
    button = getattr(window, opener)
    available = window._workbench.width()
    button.click()
    assert window._splitter.sizes()[1] == window._inspector.width() > 0
    assert window._workbench.width() < available
    window._inspector._close.click()
    assert window._inspector.isHidden() and not button.isChecked()
    qtbot.waitUntil(lambda: window._workbench.width() == available)


def test_inspector_remembers_width_when_reopened(qtbot, ui_artifacts, tmp_path) -> None:
    window, _, _ = _window(qtbot, ui_artifacts, tmp_path)
    # Keep the requested wide layout even on a 1024px Windows test desktop.
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    window.resize(1220, 730)
    window._inspect_button.click()
    window._splitter.setSizes([600, 420])
    width = window._inspector.width()
    assert width > 350
    window._inspector._close.click()
    qtbot.waitUntil(lambda: window._splitter.sizes()[1] == 0)
    window._inspect_button.click()
    assert abs(window._splitter.sizes()[1] - width) <= 1
    assert abs(window._inspector.width() - width) <= 1


def test_fullscreen_sidebar_drag_resizes_the_sidebar_independently(qtbot, ui_artifacts, tmp_path) -> None:
    from tests.support.ui_queries import find_control

    window, _harness, _executor = _window(qtbot, ui_artifacts, tmp_path)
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
