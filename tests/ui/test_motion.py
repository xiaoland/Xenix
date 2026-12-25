"""Rendered interaction contracts; sample animation time without depending on frame cadence."""

import pytest
from PySide6.QtCore import QAbstractAnimation, QPoint, Qt
from PySide6.QtGui import QColor, QWheelEvent
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QScrollBar, QTabWidget, QToolButton, QVBoxLayout, QWidget

from xenix.ui import motion
from xenix.ui.conversation.composer import ChatComposer
from xenix.ui.conversation.timeline import ChatTimeline
from xenix.ui.design import COLORS, apply_theme, style_button, style_scrollbar, style_tabs


def _pixel(widget, x, y):
    image = widget.grab().toImage()
    ratio = image.devicePixelRatio()
    return image.pixelColor(round(x * ratio), round(y * ratio))


@pytest.mark.parametrize("button_type", [QPushButton, QToolButton])
def test_press_is_immediate_and_release_can_be_interrupted(qtbot, monkeypatch, button_type):
    monkeypatch.setattr(motion, "duration", lambda _widget, limit: limit)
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
    button.grab()
    fill = button.findChild(motion.ButtonFill)
    fill.setCurrentTime(fill.duration() // 4)
    midway = _pixel(button, 12, 12)
    # Release eases back toward the resting or hover fill; both sit between pressed and resting on the accent's blue channel.
    assert QColor(COLORS.action_pressed).blue() < midway.blue() < QColor(COLORS.action).blue()
    qtbot.keyPress(button, Qt.Key.Key_Space)
    assert _pixel(button, 12, 12) == QColor(COLORS.action_pressed)
    qtbot.keyRelease(button, Qt.Key.Key_Space)
    button.setEnabled(False)
    assert _pixel(button, 12, 12) == QColor(COLORS.canvas)
    assert button.geometry() == geometry and fill.state() == QAbstractAnimation.State.Stopped


def test_tabs_track_the_latest_page_after_navigation_and_relayout(qtbot, monkeypatch):
    monkeypatch.setattr(motion, "duration", lambda _widget, limit: limit)
    tabs = QTabWidget()
    qtbot.addWidget(tabs)
    style_tabs(tabs)
    for name in ("Data", "Results", "Tasks"):
        tabs.addTab(QLabel(name), name)
    tabs.resize(500, 180)
    tabs.show()
    bar = tabs.tabBar()
    marker = bar.findChild(motion.TabIndicator)
    tabs.setCurrentIndex(2)
    marker._slide.setCurrentTime(45)
    halfway = marker.x()
    assert 0 < halfway < bar.tabRect(2).x()
    qtbot.keyClick(bar, Qt.Key.Key_Left)
    assert tabs.currentWidget().text() == "Results" and marker.x() == halfway
    tabs.setTabText(0, "Registered datasets")
    tabs.grab()
    assert marker.x() == bar.tabRect(1).x()
    assert marker.width() == bar.tabRect(1).width()
    assert marker.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    tabs.hide()
    assert not any(a.state() == QAbstractAnimation.State.Running for a in tabs.findChildren(QAbstractAnimation))


def test_disabled_motion_and_editor_focus_outline_follow_the_surface(qtbot):
    host = QWidget()
    qtbot.addWidget(host)
    apply_theme(host)
    layout = QVBoxLayout(host)
    composer = ChatComposer(host, fixed_model="Xenix AI")
    bar = QScrollBar(Qt.Orientation.Horizontal, host)
    style_scrollbar(bar, transient=True)
    layout.addWidget(composer)
    layout.addWidget(bar)
    host.setStyleSheet("* { widget-animation-duration: 0; }")
    host.show()
    host.activateWindow()
    composer.editor.setFocus()
    qtbot.waitUntil(composer.editor.hasFocus)
    composer.editor.setPlainText("One\nTwo\nThree")
    host.resize(630, 250)
    frame = composer._composer
    qtbot.waitUntil(lambda: composer.editor.height() > 45)
    # The composer's focus edge is the neutral field baseline; the blue ring is reserved for keyboard focus.
    assert _pixel(frame, 35, frame.height() - 1) == QColor(COLORS.control_border)
    assert composer.editor.hasFocus()
    bar.setValue(12)
    assert bar.graphicsEffect().opacity() == 1.0
    motion.reveal(composer)
    assert not any(a.state() == QAbstractAnimation.State.Running for a in host.findChildren(QAbstractAnimation))
    host.hide()
    assert bar.graphicsEffect().opacity() == 0.0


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


@pytest.mark.parametrize("compact, above", [(True, True), (False, False)])
def test_picker_opens_from_the_attached_edge_and_accepts_keys_during_motion(qtbot, monkeypatch, compact, above):
    from xenix.ui import picker

    monkeypatch.setattr(motion, "duration", lambda _widget, limit: limit)
    owner = QWidget()
    qtbot.addWidget(owner)
    owner.resize(400, 230)
    box = picker.Picker(owner, compact=compact)
    # Qt can clamp the list to the physical screen, including the taskbar.
    # Leave enough rows for the popup to extend clearly past the anchor.
    box.addItems(["First", "Second", "Third", "Fourth", "Fifth", "Sixth", "Seventh", "Eighth"])
    box.setGeometry(30, owner.height() - 34 if above else 18, 170, 34)
    screen = owner.screen().availableGeometry()
    top = screen.bottom() + 1 - owner.height() if above else screen.top() + 20
    owner.setGeometry(screen.center().x() - owner.width() // 2, top, owner.width(), owner.height())
    with qtbot.waitExposed(owner):
        owner.show()
    owner.raise_()
    owner.activateWindow()
    box.setFocus()
    qtbot.waitUntil(lambda: owner.isActiveWindow() and box.hasFocus())
    changes = []
    box.currentIndexChanged.connect(changes.append)
    effect = Qt.UIEffect.UI_AnimateCombo
    previous = QApplication.isEffectEnabled(effect)
    overlay = box.view().window()
    slide = box._slide

    def activate_popup_owner():
        # Offscreen can activate the popup as a separate window. Cocoa keeps the owner active.
        if QApplication.platformName() == "offscreen" and QApplication.activeWindow() is overlay:
            owner.activateWindow()
            QApplication.processEvents()

    # Let Qt deliver the native popup's expose and focus events before sending
    # keys, without advancing the animation while the window is being mapped.
    with qtbot.waitExposed(overlay):
        qtbot.mouseClick(box, Qt.MouseButton.LeftButton)
        slide.pause()
    activate_popup_owner()
    slide.resume()
    assert QApplication.isEffectEnabled(effect) == previous
    assert QApplication.activePopupWidget() is overlay
    assert (overlay.geometry().center().y() < box.mapToGlobal(box.rect().center()).y()) == above
    slide.setCurrentTime(slide.duration() // 4)
    visible = overlay.mask().boundingRect()
    assert 0 < visible.height() < overlay.height()
    assert visible.bottom() == overlay.rect().bottom() if above else visible.top() == 0
    qtbot.keyClick(box.view(), Qt.Key.Key_Down)
    assert box.view().currentIndex().row() == 1 and not changes
    qtbot.keyClick(box.view(), Qt.Key.Key_Escape)
    assert not overlay.isVisible() and QApplication.activePopupWidget() is None
    assert box.hasFocus() and not changes
    assert box._exit.height() == visible.height()
    slide.setCurrentTime(slide.duration() // 2)
    closing = box._exit.height()
    assert 0 < closing < visible.height()
    assert box._exit.windowFlags() & Qt.WindowType.WindowTransparentForInput
    with qtbot.waitExposed(overlay):
        box.showPopup()
        assert box._exit is None and overlay.mask().boundingRect().height() == closing
        assert box.view().currentIndex().row() == box.currentIndex() == 0
        slide.setCurrentTime(slide.duration())
    assert overlay.mask().isEmpty()
    # Deliver Qt's queued popup activation before the next key sequence. Even a plain
    # QComboBox otherwise activates its already hidden popup after Return on offscreen.
    QApplication.processEvents()
    activate_popup_owner()
    qtbot.keyClick(box.view(), Qt.Key.Key_Down)
    qtbot.keyClick(box.view(), Qt.Key.Key_Return)
    assert changes == [1] and not overlay.isVisible()
    qtbot.waitUntil(lambda: box._exit is None)
    assert box.currentText() == "Second" and box.hasFocus()
    box.showPopup()
    slide.setCurrentTime(slide.duration() // 2)
    owner.hide()
    assert box._exit is None and not overlay.isVisible()
    assert slide.state() == QAbstractAnimation.State.Stopped


def test_composer_picker_wheel_focus_long_names_and_reduced_motion(qtbot):
    composer = ChatComposer()
    qtbot.addWidget(composer)
    composer.resize(440, 220)
    long_label = "Local provider / " + "extended-" * 7 + "model"
    composer.set_model_options([("local/fast", "Fast"), ("local/long", long_label)])
    composer.set_workspace_context({3: "Quarterly sales"}, selected=None, draft=True)
    box = composer.model_picker
    box.setStyleSheet(box.styleSheet() + "QComboBox { widget-animation-duration: 0; }")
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
    assert box._slide.state() == QAbstractAnimation.State.Stopped
    assert box.view().window().mask().isEmpty()
    qtbot.keyClick(box.view(), Qt.Key.Key_Down)
    qtbot.keyClick(box.view(), Qt.Key.Key_Return)
    assert box._exit is None and box.currentData() == "local/long"
    assert composer.rect().contains(composer.send_button.mapTo(composer, composer.send_button.rect().bottomRight()))
    composer._project_picker.setCurrentIndex(1)
    assert composer._project_picker.toolTip() == "Quarterly sales"


def test_picker_list_opens_below_the_field_at_least_as_wide(qtbot, monkeypatch):
    from xenix.ui import picker

    monkeypatch.setattr(motion, "duration", lambda _widget, _limit: 0)
    owner = QWidget()
    qtbot.addWidget(owner)
    owner.resize(400, 300)
    box = picker.Picker(owner)
    box.addItems(["简体中文", "English", "日本語"])
    box.setGeometry(40, 20, 260, 32)
    with qtbot.waitExposed(owner):
        owner.show()
    box.showPopup()
    popup = box.view().window()
    qtbot.waitUntil(popup.isVisible)
    # The macOS style starts the list over the field and narrower; Picker corrects it.
    popup.setGeometry(popup.x() - 7, popup.y() - 31, 242, popup.height())
    box._align_popup()
    origin = box.mapToGlobal(QPoint(0, 0))
    assert (popup.x(), popup.y(), popup.width()) == (origin.x(), origin.y() + box.height(), box.width())
    box.hidePopup()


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
