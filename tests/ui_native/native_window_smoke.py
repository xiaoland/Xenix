from __future__ import annotations

import os


os.environ["QT_QPA_PLATFORM"] = "windows"

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QTextLayout
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QFrame, QLineEdit, QTextBrowser, QToolButton, QVBoxLayout
from pytestqt.qtbot import QtBot

from tests.support.ui_queries import find_control
from tests.ui.pytest_plugin import UiArtifactRegistry
from tests.ui.scenario_adapter import attach_scenario
from xenix.ui.chatbot import ThreadDetailView
from xenix.ui.conversation.widgets import ChatMessageBubble, UserMessageCard
from xenix.ui.conversation.work_process import WorkProcess
from xenix.ui.design import COLORS, WINDOWS_CJK_FAMILY


def test_native_chat_window_expose_focus_dialog_and_user_bubble(
    qapp: QApplication,
    qtbot: QtBot,
    ui_artifacts: UiArtifactRegistry,
) -> None:
    assert QApplication.platformName() == "windows"
    scenario, handle = attach_scenario(qapp, qtbot, "chat.mixed-timeline")
    view = handle.root
    assert isinstance(view, ThreadDetailView)
    ui_artifacts.register(view, name="chat-native-window")
    view.resize(scenario.viewport_width, scenario.viewport_height)

    with qtbot.waitExposed(view, timeout=5_000):
        view.show()
    with qtbot.waitActive(view, timeout=5_000):
        view.raise_()
        view.activateWindow()
    view.composer.editor.setFocus(Qt.FocusReason.OtherFocusReason)
    qtbot.waitUntil(lambda: qapp.focusWidget() is view.composer.editor, timeout=5_000)

    user_card = view.findChild(UserMessageCard)
    assistant_card = view.findChild(QFrame, "chatMessageAssistant")
    assert user_card is not None and assistant_card is not None
    user_bubble = user_card.parentWidget()
    assistant_bubble = assistant_card.parentWidget()
    assert isinstance(user_bubble, ChatMessageBubble) and isinstance(assistant_bubble, ChatMessageBubble)
    edit = find_control(user_bubble, "chat.message.edit", QToolButton)
    user_copy = find_control(user_bubble, "chat.message.copy", QToolButton)
    answer_copy = find_control(assistant_bubble, "chat.message.copy", QToolButton)
    assert len(user_bubble.findChildren(QToolButton)) == 2
    assert len(assistant_bubble.findChildren(QToolButton)) == 1
    for action in (edit, user_copy, answer_copy):
        assert action.isVisible() and action.accessibleName() and not action.icon().isNull() and not action.text()
    assistant_text = assistant_bubble.findChild(QTextBrowser, "chatMessageBody")
    assert assistant_text is not None
    for document in (view.composer.editor.document(), assistant_text.document()):
        text = QTextLayout("华东需要季度分析", document.defaultFont())
        text.beginLayout()
        text.createLine().setLineWidth(400)
        text.endLayout()
        assert {run.rawFont().familyName() for run in text.glyphRuns()} == {WINDOWS_CJK_FAMILY}

    available = view.screen().availableSize() - (view.frameSize() - view.size())
    wide = min(980, available.width())

    def check_at_width(width: int) -> None:
        previous_card_width = user_card.width()
        view.resize(width, min(scenario.viewport_height, available.height()))

        def check_actions() -> None:
            assert view.width() == width and user_card.width() != previous_card_width
            assert edit.geometry().right() < user_copy.geometry().left()
            assert user_copy.geometry().right() == user_card.geometry().right()
            assert answer_copy.geometry().left() == assistant_card.geometry().left()
            assert all(button.geometry().top() > user_card.geometry().bottom() for button in (edit, user_copy))
            assert answer_copy.geometry().top() > assistant_card.geometry().bottom()

        qtbot.waitUntil(check_actions, timeout=5_000)
        user_card.repaint()
        image = user_card.grab().toImage()
        assert image.width() > 0 and image.height() > 0
        assert image.pixelColor(image.width() // 2, 2) == QColor(COLORS.user_message)

    check_at_width(min(760, wide * 4 // 5))
    check_at_width(wide)

    group = view.findChild(WorkProcess)
    assert group is not None and group._toggle.isVisible() and not group._toggle.isChecked()
    QTest.mouseClick(group._toggle, Qt.MouseButton.LeftButton)
    disclosure = group.findChild(QToolButton, "chatToolCallChevron")
    result = group.findChild(QTextBrowser, "chatToolCallDetail")
    assert disclosure is not None and disclosure.isVisible() and result is not None and not result.isVisible()
    view.timeline._scroll.ensureWidgetVisible(disclosure)
    qapp.processEvents()
    QTest.mouseClick(disclosure, Qt.MouseButton.LeftButton)
    assert result.isVisible()
    QTest.mouseClick(disclosure, Qt.MouseButton.LeftButton)
    assert not result.isVisible() and disclosure.arrowType() == Qt.ArrowType.RightArrow

    # Compare the same window region without the indicator to isolate its paint from the platform palette.
    QTest.mouseClick(disclosure, Qt.MouseButton.LeftButton)
    assert result.isVisible() and disclosure.arrowType() == Qt.ArrowType.DownArrow
    icon_region = QRect(disclosure.mapTo(view, disclosure.rect().topLeft()), disclosure.size())
    rendered = view.grab(icon_region).toImage()
    disclosure.setArrowType(Qt.ArrowType.NoArrow)
    blank = view.grab(icon_region).toImage()
    disclosure.setArrowType(Qt.ArrowType.DownArrow)
    w, h = rendered.width(), rendered.height()
    center = QRect(w // 4, h // 4, w // 2, h // 2)
    assert rendered.copy(center) != blank.copy(center)

    dialog = QDialog(view)
    dialog.setWindowTitle("Synthetic native dialog")
    dialog_editor = QLineEdit(dialog)
    QVBoxLayout(dialog).addWidget(dialog_editor)
    qtbot.addWidget(dialog)
    with qtbot.waitExposed(dialog, timeout=5_000):
        dialog.show()
    with qtbot.waitActive(dialog, timeout=5_000):
        dialog.raise_()
        dialog.activateWindow()
    dialog_editor.setFocus(Qt.FocusReason.OtherFocusReason)
    qtbot.waitUntil(lambda: qapp.focusWidget() is dialog_editor, timeout=5_000)
    dialog.accept()
