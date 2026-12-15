"""Slide the workbench inspector without rewrapping its contents at each frame."""

from __future__ import annotations

from typing import cast

from PySide6.QtCore import QEasingCurve, QSignalBlocker, QVariantAnimation
from PySide6.QtGui import QHideEvent, QPaintEvent, QPainter, QPixmap, QResizeEvent
from PySide6.QtWidgets import QSplitter, QWidget

from .motion import duration


class InspectorSlide(QWidget):
    """Clip a full-width inspector while the splitter gives space back to the conversation."""

    def __init__(self, splitter: QSplitter, panel: QWidget) -> None:
        super().__init__()
        self._splitter = splitter
        self._panel = panel
        self._preferred = 333
        self._closing_frame: QPixmap | None = None
        self._slide = QVariantAnimation(self)
        self._slide.setEasingCurve(QEasingCurve.Type.InOutQuad)
        self._slide.valueChanged.connect(self._place)
        self._slide.finished.connect(self._settle)
        self.setMaximumWidth(panel.maximumWidth())
        panel.setParent(self)
        self.hide()
        splitter.addWidget(self)
        splitter.splitterMoved.connect(self._dragged)

    def set_open(self, opened: bool) -> None:
        was_open = not self._panel.isHidden()
        if opened == was_open:
            return
        start = 0 if self.isHidden() else self.width()
        if not opened and not self._running():
            self._preferred = self._panel.width()
        self._slide.stop()
        self.setMinimumWidth(0)
        target = 0
        ms = duration(self._splitter, 210 if opened else 180)
        if opened:
            self._closing_frame = None
            self.show()
            # The conversation may leave less space than the preferred width.
            left, _ = cast(tuple[int, int], self._splitter.getRange(1))
            available = self._splitter.width() - self._splitter.handleWidth() - left
            target = max(self._panel.minimumWidth(), min(self._preferred, available))
            self._panel.resize(target, self.height())
            self._panel.show()
        else:
            # Release focus and stop live reads immediately, even if navigation
            # changes the inspector's context before the last frame slides out.
            if ms:
                self._closing_frame = self._panel.grab()
            self._panel.hide()
        ms = round(ms * min(1.0, abs(target - start) / self._preferred) ** 0.5)
        if ms:
            # Resetting a running animation can emit its previous endpoint.
            with QSignalBlocker(self._slide):
                self._slide.setDuration(ms)
                self._slide.setStartValue(start)
                self._slide.setEndValue(target)
                self._slide.start()
            self._place(start)
        else:
            self._place(target)
            self._settle()

    def _running(self) -> bool:
        return self._slide.state() == QVariantAnimation.State.Running

    def _place(self, width: int) -> None:
        available = self._splitter.width() - self._splitter.handleWidth()
        self._splitter.setSizes([max(1, available - width), width])

    def _settle(self) -> None:
        self._closing_frame = None
        if self._panel.isHidden():
            self.hide()
        else:
            self.setMinimumWidth(self._panel.minimumWidth())
            self._panel.resize(self.size())

    def _dragged(self) -> None:
        if self._running() and not self._panel.isHidden():
            self._slide.stop()
            self._settle()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if not self._panel.isHidden():
            width = self._panel.width() if self._running() else self.width()
            self._panel.resize(width, self.height())

    def paintEvent(self, event: QPaintEvent) -> None:
        if self._closing_frame is not None:
            with QPainter(self) as painter:
                painter.drawPixmap(0, 0, self._closing_frame)

    def hideEvent(self, event: QHideEvent) -> None:
        if self._running():
            self._slide.stop()
            self._place(self._preferred if not self._panel.isHidden() else 0)
            self._settle()
        super().hideEvent(event)
