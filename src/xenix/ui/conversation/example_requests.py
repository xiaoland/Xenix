"""Example requests that rotate inside an untouched composer, erased and typed like someone writing them."""

from __future__ import annotations

from collections.abc import Callable
import random

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QInputMethodEvent, QKeyEvent, QKeySequence, QTextCursor
from PySide6.QtWidgets import QPlainTextEdit, QWidget


class ExampleRequestRotator(QObject):
    """Owns the composer text only until the user touches it.

    The first request appears at once so it can be sent immediately; later ones rotate in with a typewriter effect.
    Any key, click, input-method or Send interaction first restores the whole current request, so a half-typed
    sentence is never sent or edited. Typed characters, input-method text and paste replace the example instead.
    """

    HOLD_MS = 6000
    ERASE_MS = 12
    TYPE_MS = 45

    def __init__(
        self,
        editor: QPlainTextEdit,
        questions: Callable[[], tuple[str, ...]],
        *,
        guards: tuple[QWidget, ...] = (),
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._editor = editor
        self._questions = questions
        self._index: int | None = None
        self._target = ""
        self._written: str | None = None
        self._active = False
        self._erasing = False
        self._writing = False
        self._hold = QTimer(self)
        self._hold.setSingleShot(True)
        self._hold.timeout.connect(self.rotate)
        self._tick = QTimer(self)
        self._tick.timeout.connect(self._step)
        editor.textChanged.connect(self._text_changed)
        for watched in (editor, editor.viewport(), *guards):
            watched.installEventFilter(self)

    @property
    def active(self) -> bool:
        return self._active

    @property
    def animating(self) -> bool:
        return self._tick.isActive()

    @property
    def index(self) -> int | None:
        return self._index

    def owns(self, text: str) -> bool:
        """True while the editor shows nothing but an example the user has not changed."""
        return self._active or (self._written is not None and text == self._written)

    def start(self, index: int | None = None) -> None:
        count = len(self._questions())
        if index is None:
            others = [item for item in range(count) if item != self._index] or [0]
            index = random.choice(others)
        self._index = index % count
        self._target = self._questions()[self._index]
        self._active = True
        self._tick.stop()
        self._write(self._target)
        self._hold.start(self.HOLD_MS)

    def rotate(self) -> None:
        """Erase the current example and type the next one."""
        if not self._active or not self._editor.isVisible():
            return
        count = len(self._questions())
        self._index = ((self._index or 0) + 1) % count
        self._target = self._questions()[self._index]
        self._erasing = True
        self._tick.start(self.ERASE_MS)

    def stop(self, *, clear: bool = False) -> None:
        self._hold.stop()
        self._tick.stop()
        self._active = False
        if clear:
            self._write("")
        self._written = None

    def _release(self) -> None:
        # The user takes over: show the whole request and stop rotating.
        self._hold.stop()
        if self._tick.isActive():
            self._tick.stop()
            self._write(self._target)
        self._active = False

    def _write(self, text: str) -> None:
        self._writing = True
        try:
            self._editor.setPlainText(text)
            self._editor.moveCursor(QTextCursor.MoveOperation.End)
        finally:
            self._writing = False
        self._written = text

    def _step(self) -> None:
        current = self._editor.toPlainText()
        if self._erasing:
            if current:
                self._write(current[:-2])
                return
            self._erasing = False
            self._tick.setInterval(self.TYPE_MS)
        if len(current) < len(self._target):
            self._write(self._target[: len(current) + 1])
            return
        self._tick.stop()
        self._hold.start(self.HOLD_MS)

    def _text_changed(self) -> None:
        if not self._writing and self._active:
            # Someone else filled the composer, such as a restored draft or a starter.
            self._hold.stop()
            self._tick.stop()
            self._active = False
            self._written = None

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if not self._active:
            return False
        kind = event.type()
        if kind == QEvent.Type.KeyPress and isinstance(event, QKeyEvent):
            replaces = event.matches(QKeySequence.StandardKey.Paste) or (
                bool(event.text()) and event.text().isprintable()
                and not event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)
            )
            self._release()
            if replaces and watched in (self._editor, self._editor.viewport()):
                self._write("")
        elif kind == QEvent.Type.InputMethod and isinstance(event, QInputMethodEvent):
            if event.preeditString() or event.commitString():
                self._release()
                self._write("")
        elif kind == QEvent.Type.MouseButtonPress:
            self._release()
        return False
