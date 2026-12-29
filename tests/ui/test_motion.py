"""Rendered interaction contracts; sample animation time without depending on frame cadence."""

import pytest
from PySide6.QtCore import QAbstractAnimation, QPoint, Qt
from PySide6.QtGui import QColor, QWheelEvent
from PySide6.QtWidgets import (
    QApplication, QPushButton, QScrollBar, QStyle, QStyleOptionComboBox, QToolButton, QVBoxLayout, QWidget,
)

from xenix.ui import motion
from xenix.ui.conversation.composer import ChatComposer
from xenix.ui.conversation.timeline import ChatTimeline
from xenix.ui.design import COLORS, apply_theme, style_button


def _pixel(widget, x, y):
    image = widget.grab().toImage()
    ratio = image.devicePixelRatio()
    return image.pixelColor(round(x * ratio), round(y * ratio))


@pytest.mark.parametrize("button_type", [QPushButton, QToolButton])
def test_button_states_paint_the_role_colors(qtbot, button_type):
    host = QWidget()
    qtbot.addWidget(host)
    button = button_type(host)
    button.setFixedSize(110, 36)
    style_button(button, "primary")
    host.show()
    geometry = button.geometry()
    qtbot.mousePress(button, Qt.MouseButton.LeftButton)
    assert _pixel(button, 12, 12) == QColor(COLORS.action_pressed)
    qtbot.mouseRelease(button, Qt.MouseButton.LeftButton)
    button.setEnabled(False)
    assert _pixel(button, 12, 12) == QColor(COLORS.subtle)
    assert button.geometry() == geometry


def test_disabled_motion_applies_the_final_state_at_once(qtbot):
    host = QWidget()
    qtbot.addWidget(host)
    apply_theme(host)
    composer = ChatComposer(host, fixed_model="Xenix AI")
    QVBoxLayout(host).addWidget(composer)
    host.setStyleSheet("* { widget-animation-duration: 0; }")
    host.show()
    motion.reveal(composer)
    assert not any(a.state() == QAbstractAnimation.State.Running for a in host.findChildren(QAbstractAnimation))


def test_back_to_latest_yields_to_reader_and_does_not_sweep_long_history(qtbot, monkeypatch):
    monkeypatch.setattr(motion, "duration", lambda _widget, limit: limit)
    timeline = ChatTimeline()
    qtbot.addWidget(timeline)
    timeline.resize(560, 280)
    timeline._message_column.setMinimumHeight(2400)
    timeline.show()
    bar = timeline._scroll.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 3 * bar.pageStep() > 0)

    bar.setValue(bar.maximum() - 180)
    timeline.scroll_to_bottom_button.click()
    timeline._jump.setCurrentTime(40)
    assert bar.maximum() - 180 < bar.value() < bar.maximum()
    bar.triggerAction(QScrollBar.SliderAction.SliderSingleStepSub)
    assert timeline._jump.state() == QAbstractAnimation.State.Stopped
    assert bar.value() < bar.maximum()
    timeline.scroll_to_bottom_button.click()
    qtbot.waitUntil(lambda: bar.value() == bar.maximum())
    assert not timeline.scroll_to_bottom_button.isVisible()

    bar.setValue(0)
    timeline.scroll_to_bottom_button.click()
    assert bar.value() == bar.maximum() and timeline._jump.state() == QAbstractAnimation.State.Stopped


def test_composer_shows_model_name_when_it_fits(qtbot):
    composer = ChatComposer()
    qtbot.addWidget(composer)
    label = "DeepSeek-V4.1-Flash"
    composer.set_model_options([("cloud/flash", label), ("cloud/small", "Small")])
    composer.show()
    picker = composer.model_picker
    option = QStyleOptionComboBox()
    picker.initStyleOption(option)
    field = picker.style().subControlRect(
        QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, picker,
    )
    assert picker.fontMetrics().elidedText(label, Qt.TextElideMode.ElideRight, field.width()) == label


def test_composer_picker_wheel_focus_and_long_names(qtbot):
    composer = ChatComposer()
    qtbot.addWidget(composer)
    composer.resize(440, 220)
    long_label = "Local provider / " + "extended-" * 7 + "model"
    composer.set_model_options([("local/fast", "Fast"), ("local/long", long_label)])
    composer.set_workspace_context({3: "Quarterly sales"}, selected=None, draft=True)
    box = composer.model_picker
    composer.show()
    composer.raise_()
    composer.activateWindow()
    composer.editor.setFocus()
    qtbot.waitUntil(composer.editor.hasFocus)
    center = box.rect().center()
    wheel = QWheelEvent(
        center, box.mapToGlobal(center), QPoint(), QPoint(0, -120), Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.ScrollUpdate, False,
    )
    QApplication.sendEvent(box, wheel)
    assert not wheel.isAccepted() and box.currentData() == "local/fast"
    assert box.itemData(1, Qt.ItemDataRole.ToolTipRole) == long_label
    box.showPopup()
    assert box.view().isVisible() and box.view().width() > box.width()
    qtbot.keyClick(box.view(), Qt.Key.Key_Down)
    qtbot.keyClick(box.view(), Qt.Key.Key_Return)
    assert box.currentData() == "local/long"
    assert composer.rect().contains(composer.send_button.mapTo(composer, composer.send_button.rect().bottomRight()))
    composer._project_picker.setCurrentIndex(1)
    assert composer._project_picker.toolTip() == "Quarterly sales"


def test_macos_reduce_motion_turns_transitions_off(qtbot, monkeypatch):
    import sys

    widget = QWidget()
    qtbot.addWidget(widget)
    with qtbot.waitExposed(widget):
        widget.show()
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(motion, "_macos_reduce_motion", lambda: lambda: True)
    assert motion.duration(widget, 200) == 0
    monkeypatch.setattr(motion, "_macos_reduce_motion", lambda: lambda: False)
    hint = widget.style().styleHint(motion.QStyle.StyleHint.SH_Widget_Animation_Duration, None, widget)
    assert motion.duration(widget, 200) == min(200, hint)


def test_macos_splash_is_an_ordinary_window_that_does_not_float_over_other_apps():
    from xenix.ui.startup_splash import splash_window_flags

    T = Qt.WindowType
    mac = splash_window_flags("darwin")
    assert mac & T.FramelessWindowHint and not mac & T.WindowStaysOnTopHint
    assert (mac & T.WindowType_Mask) == T.Window
    assert splash_window_flags("win32") & T.WindowStaysOnTopHint
