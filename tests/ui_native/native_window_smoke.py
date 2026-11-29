from __future__ import annotations

import os


os.environ["QT_QPA_PLATFORM"] = "windows"

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QTextLayout
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit, QStyle, QTextBrowser, QToolButton, QVBoxLayout
from pytestqt.qtbot import QtBot

from tests.ui.pytest_plugin import UiArtifactRegistry
from tests.ui.scenario_adapter import attach_scenario
from xenix.ui.chatbot import ChatMessageBubble, ThreadDetailView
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

    message_bubbles = view.findChildren(ChatMessageBubble)
    user_bubble = next(bubble for bubble in message_bubbles if bubble._author == "You")
    assistant_bubble = next(bubble for bubble in message_bubbles if bubble._author == "Xenix")
    assistant_text = assistant_bubble.findChild(QTextBrowser, "chatMessageBody")
    assert assistant_text is not None
    for document in (view.composer.editor.document(), assistant_text.document()):
        text = QTextLayout("华东需要季度分析", document.defaultFont())
        text.beginLayout()
        text.createLine().setLineWidth(400)
        text.endLayout()
        assert {run.rawFont().familyName() for run in text.glyphRuns()} == {WINDOWS_CJK_FAMILY}
    for width in (760, 980):
        previous_card_width = user_bubble._card.width()
        view.resize(width, scenario.viewport_height)
        qtbot.waitUntil(
            lambda target_width=width, prior_width=previous_card_width: (
                view.width() == target_width and user_bubble._card.width() != prior_width
            ),
            timeout=5_000,
        )
        user_bubble._card.repaint()
        image = user_bubble._card.grab().toImage()
        assert image.width() > 0 and image.height() > 0
        assert image.pixelColor(image.width() // 2, 2) == QColor(COLORS.user_message)
        for bubble, action_count in ((user_bubble, 2), (assistant_bubble, 1)):
            buttons = bubble.findChildren(QToolButton)
            assert len(buttons) == action_count
            assert all(button.accessibleName() and not button.icon().isNull() and not button.text() for button in buttons)
            qtbot.waitUntil(
                lambda rightmost=buttons[-1], card=bubble._card: rightmost.geometry().right() == card.geometry().right()
            )
            assert all(button.geometry().top() > bubble._card.geometry().bottom() for button in buttons)

    disclosure = view.findChild(QToolButton, "chatToolCallChevron")
    result = view.findChild(QTextBrowser, "chatToolCallDetail")
    assert disclosure is not None and result is not None and not result.isVisible()
    qtbot.mouseClick(disclosure, Qt.MouseButton.LeftButton)
    assert result.isVisible()
    qtbot.mouseClick(disclosure, Qt.MouseButton.LeftButton)
    assert not result.isVisible()

    # A native style with animations disabled still paints the indicator in the whole window.
    disclosure.setStyleSheet(disclosure.styleSheet() + "\nQToolButton { widget-animation-duration: 0; }")
    assert disclosure.style().styleHint(QStyle.StyleHint.SH_Widget_Animation_Duration, None, disclosure) == 0
    qtbot.mouseClick(disclosure, Qt.MouseButton.LeftButton)
    assert result.isVisible()
    icon_region = QRect(disclosure.mapTo(view, disclosure.rect().topLeft()), disclosure.size())
    icon_image = view.grab(icon_region).toImage()
    assert any(
        icon_image.pixelColor(x, y).lightness() < 150
        for y in range(icon_image.height() // 4, icon_image.height() * 3 // 4)
        for x in range(icon_image.width() // 4, icon_image.width() * 3 // 4)
    )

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
