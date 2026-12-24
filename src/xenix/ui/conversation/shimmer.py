"""Grey gradient sweeps that mark content which has no destination yet."""

from __future__ import annotations

from collections.abc import Callable
import re
import time
from typing import Any

from PySide6.QtCore import QEasingCurve, QObject, QRectF, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QColor, QHideEvent, QLinearGradient, QPainter, QPaintEvent, QShowEvent, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QSizePolicy, QTextBrowser, QWidget

from ..design import COLORS, GEOMETRY

PENDING_LINK = "xenix-pending:"
_SWEEP_MS = 1400
_ARTIFACT_LINK = re.compile(r"(?<!!)\[([^\]\n]+)\]\((artifact://[^)\s]+)\)")
_OPEN_LINK = re.compile(r"(?<!!)\[([^\[\]\n]*)(?:\]\([^)\n]*)?$")


class LinkReadiness:
    """Whether an artifact link can be opened. Ready links are remembered; others are asked again later."""

    def __init__(self, resolver: Callable[[str], Any] | None) -> None:
        self.resolver = resolver
        self._ready: set[str] = set()

    def __call__(self, uri: str) -> bool:
        if self.resolver is None or uri in self._ready:
            return True
        try:
            artifact = self.resolver(uri)
        except Exception:
            return False
        if artifact is None or not getattr(artifact, "ready_to_open", True):
            return False
        self._ready.add(uri)
        return True


def mark_pending_links(markdown: str, ready: Callable[[str], bool], *, partial: bool = False) -> tuple[str, bool]:
    """Point links without a destination at PENDING_LINK. Returns the text and whether an artifact is pending."""
    waiting = False

    def mark(match: re.Match[str]) -> str:
        nonlocal waiting
        if ready(match[2]):
            return match[0]
        waiting = True
        return f"[{match[1]}]({PENDING_LINK}{match[2]})"

    markdown = _ARTIFACT_LINK.sub(mark, markdown)
    if partial:
        # The link being written has no destination until its closing parenthesis arrives.
        tail = _OPEN_LINK.search(markdown[-400:])
        if tail is not None:
            start = len(markdown) - len(markdown[-400:]) + tail.start()
            label = tail[1].strip()
            markdown = markdown[:start] + (f"[{label}]({PENDING_LINK})" if label else "")
    return markdown, waiting


def _sweep(phase: float, offset: float) -> QColor:
    """Grey that brightens as the sweep passes `offset` (0..1 along the text)."""
    distance = abs(offset - (phase * 1.6 - 0.3))
    weight = max(0.0, 1.0 - distance / 0.25)
    dark, light = QColor(COLORS.muted), QColor(COLORS.control_stroke)
    return QColor(
        round(dark.red() + (light.red() - dark.red()) * weight),
        round(dark.green() + (light.green() - dark.green()) * weight),
        round(dark.blue() + (light.blue() - dark.blue()) * weight),
    )


class LinkShimmer(QObject):
    """Sweeps a grey gradient across the pending links of one text browser."""

    def __init__(self, browser: QTextBrowser) -> None:
        super().__init__(browser)
        self._browser = browser
        self._ranges: list[tuple[int, int]] = []
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._tick)
        self._started = time.monotonic()

    @property
    def active(self) -> bool:
        return bool(self._ranges)

    def refresh(self) -> None:
        """Find pending links again after the browser's content changed."""
        self._ranges = []
        block = self._browser.document().begin()
        while block.isValid():
            iterator = block.begin()
            while not iterator.atEnd():
                fragment = iterator.fragment()
                if fragment.isValid() and fragment.charFormat().anchorHref().startswith(PENDING_LINK):
                    self._ranges.append((fragment.position(), fragment.length()))
                iterator += 1
            block = block.next()
        if self._ranges:
            self._browser.document().setUndoRedoEnabled(False)
            self._tick()
            self._timer.start()
        else:
            self._timer.stop()

    def _tick(self) -> None:
        if not self._browser.isVisible() and self._timer.isActive():
            return
        phase = ((time.monotonic() - self._started) * 1000 % _SWEEP_MS) / _SWEEP_MS
        total = sum(length for _, length in self._ranges) or 1
        cursor = QTextCursor(self._browser.document())
        done = 0
        for position, length in self._ranges:
            for index in range(length):
                cursor.setPosition(position + index)
                cursor.setPosition(position + index + 1, QTextCursor.MoveMode.KeepAnchor)
                style = QTextCharFormat()
                style.setForeground(_sweep(phase, (done + index + 0.5) / total))
                style.setFontUnderline(False)
                cursor.mergeCharFormat(style)
            done += length


class ShimmerBlock(QWidget):
    """Stands in for a component that is still being written."""

    def __init__(self, parent: QWidget | None = None, height: int = 40) -> None:
        super().__init__(parent)
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)
        self._phase = 0.0
        self._animation = QVariantAnimation(self)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.setDuration(_SWEEP_MS)
        self._animation.setLoopCount(-1)
        self._animation.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._animation.valueChanged.connect(self._advance)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._animation.start()

    def hideEvent(self, event: QHideEvent) -> None:
        self._animation.stop()
        super().hideEvent(event)

    def _advance(self, value: object) -> None:
        self._phase = float(value)  # type: ignore[arg-type]
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        width = rect.width() or 1.0
        centre = rect.left() + (self._phase * 1.6 - 0.3) * width
        gradient = QLinearGradient(centre - width * 0.25, 0, centre + width * 0.25, 0)
        base, light = QColor(COLORS.chrome), QColor(COLORS.canvas)
        gradient.setColorAt(0.0, base)
        gradient.setColorAt(0.5, light)
        gradient.setColorAt(1.0, base)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gradient)
        painter.drawRoundedRect(rect, GEOMETRY.control_radius, GEOMETRY.control_radius)
        painter.end()
