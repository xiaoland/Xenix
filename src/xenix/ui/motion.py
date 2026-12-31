"""Short, interruptible transitions. State and input never wait for a frame."""

from __future__ import annotations

import ctypes
import functools
import sys
from collections.abc import Callable

from PySide6.QtCore import (
    QEasingCurve, QEvent, QModelIndex, QObject, QPersistentModelIndex, QSize, Qt, QTimer, QVariantAnimation,
)
from PySide6.QtGui import QHideEvent, QPaintEvent, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView, QLabel, QStackedWidget, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTableWidget,
    QWidget,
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
        self._status.show()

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
    """Sized by the page on screen: a hidden page's minimum must not widen the window or crowd a side pane."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.currentChanged.connect(lambda: reveal(self.currentWidget()))
        self.currentChanged.connect(self.updateGeometry)

    def minimumSizeHint(self) -> QSize:
        page = self.currentWidget()
        return page.minimumSizeHint() if page is not None else super().minimumSizeHint()

    def sizeHint(self) -> QSize:
        page = self.currentWidget()
        return page.sizeHint() if page is not None else super().sizeHint()
