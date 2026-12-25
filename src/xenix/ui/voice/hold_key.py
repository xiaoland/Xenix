"""One shortcut for both habits: tap to start and tap to finish, or hold to talk and release to finish."""

from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QElapsedTimer, QEvent, QObject, Qt, Signal
from PySide6.QtGui import QKeyEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import QWidget

HOLD_MS = 350
_MODIFIER_KEYS = (
    (Qt.KeyboardModifier.ShiftModifier, Qt.Key.Key_Shift),
    (Qt.KeyboardModifier.ControlModifier, Qt.Key.Key_Control),
    (Qt.KeyboardModifier.AltModifier, Qt.Key.Key_Alt),
    (Qt.KeyboardModifier.MetaModifier, Qt.Key.Key_Meta),
)


class HoldKey(QObject):
    pressed = Signal()
    released_after_hold = Signal()

    def __init__(self, window: QWidget) -> None:
        super().__init__(window)
        self._shortcut = QShortcut(window)
        self._shortcut.setAutoRepeat(False)
        self._shortcut.activated.connect(self._activated)
        self._keys: frozenset[Qt.Key] = frozenset()
        self._elapsed = QElapsedTimer()

    def set_sequence(self, sequence: QKeySequence) -> None:
        self._shortcut.setKey(sequence)

    def _activated(self) -> None:
        self._stop_watching()
        combo = self._shortcut.key()[0]
        # Releasing any key of the combination ends a hold: macOS sends no key-up
        # for a letter while ⌘ is down, only for ⌘ itself.
        self._keys = frozenset(
            {combo.key()} | {key for modifier, key in _MODIFIER_KEYS if combo.keyboardModifiers() & modifier}
        )
        self._elapsed.invalidate()
        # Watch every key only while this one is down. QShortcut doesn't report releases.
        app = QCoreApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        self.pressed.emit()

    def recording_started(self) -> None:
        """Count the hold from here. Opening a cold microphone can block long enough to make a tap look held."""
        if self._keys and not self._elapsed.isValid():
            self._elapsed.start()

    def _stop_watching(self) -> None:
        if self._keys:
            self._keys = frozenset()
            app = QCoreApplication.instance()
            if app is not None:
                app.removeEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.ApplicationDeactivate:
            # The release went to another app. Keep recording as if the key had been tapped.
            self._stop_watching()
        elif event.type() == QEvent.Type.KeyRelease and isinstance(event, QKeyEvent):
            if event.key() in self._keys and not event.isAutoRepeat():
                held = self._elapsed.isValid() and self._elapsed.elapsed() >= HOLD_MS
                self._stop_watching()
                if held:
                    self.released_after_hold.emit()
        return False
