"""One shortcut for both habits: tap to start and tap to finish, or hold to talk and release to finish."""

from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QElapsedTimer, QEvent, QObject, Qt, Signal
from PySide6.QtGui import QKeyEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import QWidget

HOLD_MS = 350


class HoldKey(QObject):
    pressed = Signal()
    released_after_hold = Signal()

    def __init__(self, window: QWidget) -> None:
        super().__init__(window)
        self._shortcut = QShortcut(window)
        self._shortcut.setAutoRepeat(False)
        self._shortcut.activated.connect(self._activated)
        self._key: Qt.Key | None = None
        self._elapsed = QElapsedTimer()

    def set_sequence(self, sequence: QKeySequence) -> None:
        self._shortcut.setKey(sequence)

    def _activated(self) -> None:
        self._stop_watching()
        self._key = self._shortcut.key()[0].key()
        self._elapsed.invalidate()
        # Watch every key only while this one is down. QShortcut doesn't report releases.
        app = QCoreApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        self.pressed.emit()

    def recording_started(self) -> None:
        """Count the hold from here. Opening a cold microphone can block long enough to make a tap look held."""
        if self._key is not None and not self._elapsed.isValid():
            self._elapsed.start()

    def _stop_watching(self) -> None:
        if self._key is not None:
            self._key = None
            app = QCoreApplication.instance()
            if app is not None:
                app.removeEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.ApplicationDeactivate:
            # The release went to another app. Keep recording as if the key had been tapped.
            self._stop_watching()
        elif event.type() == QEvent.Type.KeyRelease and isinstance(event, QKeyEvent):
            if event.key() == self._key and not event.isAutoRepeat():
                held = self._elapsed.isValid() and self._elapsed.elapsed() >= HOLD_MS
                self._stop_watching()
                if held:
                    self.released_after_hold.emit()
        return False
