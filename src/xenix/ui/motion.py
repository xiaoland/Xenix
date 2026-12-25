"""Short, interruptible transitions. State and input never wait for a frame."""

from __future__ import annotations

import ctypes
import functools
import sys
from collections.abc import Callable

from PySide6.QtCore import (
    QEasingCurve, QEvent, QModelIndex, QObject, QPersistentModelIndex, QPoint, QPropertyAnimation,
    QRect, QRectF, Qt, QTimer, QVariantAnimation,
)
from PySide6.QtGui import QColor, QFocusEvent, QHideEvent, QPaintEvent, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QLabel, QStackedWidget, QStyle, QStyledItemDelegate, QStyleOptionViewItem,
    QTabBar, QTableWidget, QWidget,
)


@functools.cache
def _macos_reduce_motion() -> Callable[[], bool]:
    """Reads System Settings > Accessibility > Display > Reduce motion, which Qt's macOS style ignores."""
    try:
        objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
        ctypes.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
    except OSError:
        return lambda: False
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    send_id = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
    send_bool = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
    workspace = send_id(objc.objc_getClass(b"NSWorkspace"), objc.sel_registerName(b"sharedWorkspace"))
    selector = objc.sel_registerName(b"accessibilityDisplayShouldReduceMotion")
    if not workspace or not selector:
        return lambda: False
    return lambda: bool(send_bool(workspace, selector))


def duration(widget: QWidget, limit: int) -> int:
    """Return the permitted milliseconds for this transition. Zero means apply the final state immediately.

    Query motion.duration at the point of use so all surfaces observe the same motion policy.
    """
    if not widget.isVisible():
        return 0
    hint = widget.style().styleHint(QStyle.StyleHint.SH_Widget_Animation_Duration, None, widget)
    if hint <= 0:
        return 0
    if sys.platform == "win32":
        # Fusion can request motion even with Windows animation effects off.
        enabled = ctypes.c_int()
        if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0) and not enabled.value:
            return 0  # SPI_GETCLIENTAREAANIMATION
    elif sys.platform == "darwin" and _macos_reduce_motion()():
        return 0
    return min(limit, hint)


def tween(animation: QVariantAnimation, start: object, end: object, ms: int) -> None:
    animation.stop()
    animation.setEasingCurve(QEasingCurve.Type.OutCubic)
    animation.setDuration(ms)
    animation.setStartValue(start)
    animation.setEndValue(end)
    animation.start()


_KEYBOARD_FOCUS_REASONS = (
    Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason, Qt.FocusReason.ShortcutFocusReason,
)


class KeyboardFocusProperty(QObject):
    """Expose keyboard-only focus as a dynamic property so style sheets can draw a focus-visible frame."""

    def __init__(self, widget: QWidget) -> None:
        super().__init__(widget)
        self._widget = widget
        widget.setProperty("keyboardFocus", False)
        widget.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if kind == QEvent.Type.FocusIn and isinstance(event, QFocusEvent):
            self._set(event.reason() in _KEYBOARD_FOCUS_REASONS)
        elif kind == QEvent.Type.KeyPress:
            self._set(True)
        elif kind in (QEvent.Type.FocusOut, QEvent.Type.MouseButtonPress):
            self._set(False)
        return False

    def _set(self, visible: bool) -> None:
        if self._widget.property("keyboardFocus") != visible:
            self._widget.setProperty("keyboardFocus", visible)
            self._widget.style().unpolish(self._widget)
            self._widget.style().polish(self._widget)
            self._widget.update()


class ButtonFill(QVariantAnimation):
    """Paint behind the native label, icon, menu arrow and focus border."""

    def __init__(self, button: QAbstractButton) -> None:
        super().__init__(button)
        self._button = button
        self._fill = QColor()
        self._target = QColor()
        self._keyboard_focus = False
        self.valueChanged.connect(self._set_fill)
        button.installEventFilter(self)
        button.setAttribute(Qt.WidgetAttribute.WA_Hover)
        button.pressed.connect(self._press)

    def configure(self, normal: str, hover: str, pressed: str, focus: str, radius: int) -> None:
        self.stop()
        self._normal = QColor(normal)
        self._hover = QColor(hover)
        self._pressed = QColor(pressed)
        if not self._normal.alpha():
            # Fade the hover tint to clear, avoiding a muddy interpolation through black.
            self._normal = QColor(self._hover)
            self._normal.setAlpha(0)
        self._focus = QColor(focus)
        self._radius = radius
        self._fill = self._target = self._normal
        self._button.update()

    def _set_fill(self, color: QColor) -> None:
        self._fill = color
        self._button.update()

    def _press(self) -> None:
        self.stop()
        self._target = self._pressed
        self._set_fill(self._pressed)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if kind == QEvent.Type.FocusIn and isinstance(event, QFocusEvent):
            # Show the ring for keyboard navigation only; programmatic and window activation focus stay quiet.
            self._keyboard_focus = event.reason() in _KEYBOARD_FOCUS_REASONS
        elif kind == QEvent.Type.KeyPress:
            self._keyboard_focus = True
        elif kind == QEvent.Type.MouseButtonPress:
            self._keyboard_focus = False
        elif kind in (QEvent.Type.Hide, QEvent.Type.EnabledChange):
            self.stop()
            self._fill = self._target = self._normal
        elif kind == QEvent.Type.Paint and self._button.isEnabled():
            button = self._button
            down = button.isDown() or button.isChecked()
            target = self._pressed if down else self._hover if button.underMouse() else self._normal
            if target != self._target:
                self._target = target
                ms = 0 if down else duration(button, 90 if button.underMouse() else 130)
                if ms:
                    tween(self, self._fill, target, ms)
                else:
                    self.stop()
                    self._fill = target
            outline = button.hasFocus() and self._keyboard_focus
            if self._fill.alpha() or outline:
                with QPainter(button) as painter:
                    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                    painter.setBrush(self._fill)
                    rect = QRectF(button.rect())
                    if outline:
                        painter.setPen(QPen(self._focus, 2))
                        rect.adjust(1, 1, -1, -1)
                    else:
                        painter.setPen(Qt.PenStyle.NoPen)
                    painter.drawRoundedRect(rect, self._radius, self._radius)
        return False


class TabIndicator(QWidget):
    """A single underline follows the selected tab, including keyboard navigation."""

    def __init__(self, bar: QTabBar, color: str) -> None:
        super().__init__(bar)
        self._bar = bar
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setStyleSheet(f"background: {color}; border: 0;")
        self._target = QRect()
        self._slide = QPropertyAnimation(self, b"geometry", self)
        bar.currentChanged.connect(self._select)
        bar.installEventFilter(self)
        self.hide()

    def _place(self, animate: bool) -> None:
        rect = self._bar.tabRect(self._bar.currentIndex())
        if rect.isEmpty():
            self._slide.stop()
            self._target = QRect()
            self.hide()
            return
        target = QRect(rect.x(), rect.bottom() - 1, rect.width(), 2)
        if target == self._target:
            return
        ms = duration(self, 155) if animate else 0
        self._target = target
        if ms:
            tween(self._slide, self.geometry(), target, ms)
        else:
            self._slide.stop()
            self.setGeometry(target)
        self.show()

    def _select(self) -> None:
        self._place(True)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Hide:
            self._slide.stop()
            self._target = QRect()
            self.hide()
        elif event.type() in (QEvent.Type.Show, QEvent.Type.Paint):
            # Tab widths and offsets also change on translation, scrolling and resize.
            self._place(False)
        return False


class _SurfaceLayer(QWidget):
    def __init__(self, host: QWidget) -> None:
        super().__init__(host)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._host = host
        self.setGeometry(host.rect())
        host.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Resize and watched is self._host:
            self.setGeometry(self._host.rect())
        return False


class _Reveal(_SurfaceLayer):
    """Fade a light wash off live content without capturing or retaining the previous page."""

    def __init__(self, host: QWidget) -> None:
        super().__init__(host)
        self._color = host.palette().window().color()
        self._fade = QVariantAnimation(self)
        self._fade.valueChanged.connect(self._frame)
        self._fade.finished.connect(self.hide)
        self.hide()

    def play(self, ms: int) -> None:
        self.show()
        self.raise_()
        tween(self._fade, 112, 0, ms)

    def _frame(self, alpha: int) -> None:
        self._color.setAlpha(alpha)
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        with QPainter(self) as painter:
            painter.fillRect(event.rect(), self._color)

    def hideEvent(self, event: QHideEvent) -> None:
        self._fade.stop()
        self.hide()
        super().hideEvent(event)


def reveal(host: QWidget | None) -> None:
    if host is None:
        return
    ms = duration(host, 145)
    if not ms:
        return
    layer = host.findChild(_Reveal, options=Qt.FindChildOption.FindDirectChildrenOnly)
    if layer is None:
        layer = _Reveal(host)
    layer.play(ms)


class FilteredRows(QStyledItemDelegate):
    """Move only changed rows, retaining native selection, hit testing and text layout."""

    def __init__(self, view: QAbstractItemView) -> None:
        super().__init__(view)
        self._view = view
        self._rows: set[int] = set()
        self._progress = 1.0
        self._fade = QVariantAnimation(self)
        self._fade.valueChanged.connect(self._frame)
        view.setItemDelegate(self)
        view.installEventFilter(self)

    def show_changes(self, rows: set[int]) -> None:
        self._fade.stop()
        self._rows = rows
        ms = duration(self._view, 135) if rows else 0
        if ms:
            tween(self._fade, 0.0, 1.0, ms)
        else:
            self._frame(1.0)

    def _frame(self, progress: float) -> None:
        self._progress = progress
        self._view.viewport().update()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._view:
            if event.type() == QEvent.Type.Hide:
                self._fade.stop()
                self._progress = 1.0
            # The default delegate filter treats its target as a cell editor.
            return False
        return super().eventFilter(watched, event)

    def paint(
        self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        if self._progress >= 1 or index.row() not in self._rows:
            super().paint(painter, option, index)
            return
        painter.save()
        painter.setClipRect(option.rect, Qt.ClipOperation.IntersectClip)
        painter.setOpacity(0.4 + 0.6 * self._progress)
        painter.translate(0, round(4 * (1 - self._progress)))
        super().paint(painter, option, index)
        painter.restore()


class CatalogRows(FilteredRows):
    """Keep the last read visible but inert during filtering, never across scopes."""

    def __init__(self, view: QTableWidget, status: QLabel) -> None:
        super().__init__(view)
        self._table = view
        self._status = status
        self._waiting = False
        self._delay = QTimer(self)
        self._delay.setSingleShot(True)
        self._delay.timeout.connect(self._show_wait)
        status.installEventFilter(self)

    def _show_wait(self) -> None:
        self._status.setText(self.tr("Filtering…"))

    def begin_filter(self, *, reset: bool) -> None:
        if reset:
            self.end_filter()
            self._table.setRowCount(0)
            self._status.clear()
        elif not self._waiting:
            self._waiting = True
            self._table.setEnabled(False)
            self._delay.start(180)

    def end_filter(self, *, failed: bool = False) -> bool:
        if not self._waiting:
            return False
        self._delay.stop()
        self._waiting = False
        if failed:
            self._table.setRowCount(0)
        self._table.setEnabled(True)
        return True

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._status:
            if event.type() == QEvent.Type.Hide:
                self._delay.stop()
            return False
        return super().eventFilter(watched, event)


class PageStack(QStackedWidget):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.currentChanged.connect(lambda: reveal(self.currentWidget()))


class FocusOutline(_SurfaceLayer):
    """Follow the embedded editor's focus without resizing its frame or moving the caret."""

    def __init__(self, host: QWidget, editor: QWidget, color: str, radius: int) -> None:
        super().__init__(host)
        self._ink = QColor(color)
        self._ink.setAlpha(0)
        self._radius = radius
        self._fade = QVariantAnimation(self)
        self._fade.valueChanged.connect(self._frame)
        editor.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if kind in (QEvent.Type.FocusIn, QEvent.Type.FocusOut, QEvent.Type.Hide):
            alpha = 255 if kind == QEvent.Type.FocusIn else 0
            ms = duration(self, 110) if kind != QEvent.Type.Hide else 0
            if ms:
                tween(self._fade, self._ink.alpha(), alpha, ms)
            else:
                self._fade.stop()
                self._frame(alpha)
        return super().eventFilter(watched, event)

    def _frame(self, alpha: int) -> None:
        self._ink.setAlpha(alpha)
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(self._ink, 1))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), self._radius, self._radius)


class PopIn(QPropertyAnimation):
    """Small entrance offset for floating controls positioned outside a layout."""

    def __init__(self, widget: QWidget) -> None:
        super().__init__(widget, b"pos", widget)
        self._widget = widget
        widget.installEventFilter(self)

    def place(self, point: QPoint) -> None:
        if self.state() == self.State.Running and self.endValue() == point:
            return
        self.stop()
        self._widget.move(point)

    def play(self, offset: int) -> None:
        ms = duration(self._widget, 135)
        if ms:
            point = self._widget.pos()
            tween(self, point + QPoint(0, offset), point, ms)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Hide:
            self.stop()
        return False
