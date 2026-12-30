"""Recording controls that take the place of the composer's action row."""

from __future__ import annotations

import math
from collections import deque

from PySide6.QtCore import QEvent, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QHideEvent, QPainter, QPaintEvent, QShowEvent
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QStackedLayout, QWidget

from ...services.transcription import MAX_SECONDS
from ..design import COLORS, style_button, style_text
from ..icons import icon
from ..semantic_identity import identify
from .session import VoiceSession, VoiceState

_BAR_WIDTH = 3
_BAR_STEP = 6
_COUNTDOWN_SECONDS = 15
# The final words usually arrive sooner than this. Explain the wait only when there is one.
_PATIENCE_MS = 700
_QUIET_DB, _LOUD_DB = -52.0, -14.0


class Waveform(QWidget):
    """Recent loudness, newest on the right. A flat line tells the user the microphone hears nothing."""

    def __init__(self) -> None:
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._levels: deque[float] = deque(maxlen=400)
        self._pending = 0.0
        self._timer = QTimer(self, interval=60)
        self._timer.timeout.connect(self._advance)

    def reset(self) -> None:
        self._levels.clear()
        self._pending = 0.0
        self.update()

    def add_level(self, level: float) -> None:
        decibels = 20 * math.log10(max(level, 1e-6))
        self._pending = max(self._pending, min(1.0, max(0.0, (decibels - _QUIET_DB) / (_LOUD_DB - _QUIET_DB))))

    def _advance(self) -> None:
        self._levels.append(self._pending)
        self._pending = 0.0
        self.update()

    def showEvent(self, event: QShowEvent) -> None:
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        count = self.width() // _BAR_STEP
        levels = list(self._levels)[-count:]
        middle = self.height() / 2
        for index in range(count):
            position = index - (count - len(levels))
            level = levels[position] if position >= 0 else None
            painter.setBrush(QColor(COLORS.control_stroke if level is None else COLORS.ink))
            height = _BAR_WIDTH + (level or 0.0) * (self.height() - 10 - _BAR_WIDTH)
            painter.drawRoundedRect(
                QRectF(self.width() - (count - index) * _BAR_STEP, middle - height / 2, _BAR_WIDTH, height),
                _BAR_WIDTH / 2, _BAR_WIDTH / 2,
            )


class VoiceBar(QWidget):
    cancel_requested = Signal()
    primary_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._session: VoiceSession | None = None
        self._cancel = identify(QPushButton(), "chat.composer.voice.cancel")
        self._cancel.setFixedSize(34, 34)
        self._cancel.setIcon(icon("ph.x"))
        self._cancel.setIconSize(QSize(16, 16))
        style_button(self._cancel, "quiet", compact=True)
        self._cancel.clicked.connect(self.cancel_requested)
        self._waveform = Waveform()
        self._message = QLabel()
        self._message.setWordWrap(True)
        style_text(self._message, "body")
        self._center = QStackedLayout()
        self._center.addWidget(self._waveform)
        self._center.addWidget(self._message)
        self._time = identify(QLabel(), "chat.composer.voice.time")
        style_text(self._time, "caption")
        self._primary = identify(QPushButton(), "chat.composer.voice.finish")
        self._primary.setMinimumWidth(76)
        self._primary.setFixedHeight(34)
        style_button(self._primary, "primary")
        self._primary.clicked.connect(self.primary_requested)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self._cancel)
        layout.addLayout(self._center, 1)
        layout.addWidget(self._time)
        layout.addWidget(self._primary)
        self.setMinimumHeight(34)
        self._clock = QTimer(self, interval=200)
        self._clock.timeout.connect(self._sync_time)
        self._patience = QTimer(self, singleShot=True, interval=_PATIENCE_MS)
        self._patience.timeout.connect(lambda: self._center.setCurrentWidget(self._message))

    @property
    def primary_button(self) -> QPushButton:
        return self._primary

    @property
    def cancel_button(self) -> QPushButton:
        return self._cancel

    @property
    def message(self) -> str:
        return self._message.text()

    def bind(self, session: VoiceSession) -> None:
        self._session = session
        session.level_changed.connect(self._waveform.add_level)
        session.changed.connect(self.sync)
        self.sync()

    def sync(self) -> None:
        if self._session is None:
            return
        state = self._session.state
        recording = state is VoiceState.RECORDING
        failed = state is VoiceState.FAILED
        if state is VoiceState.STARTING:
            self._waveform.reset()
        finishing = state is VoiceState.TRANSCRIBING
        if not finishing:
            self._patience.stop()
            self._center.setCurrentWidget(self._waveform if recording else self._message)
        elif not self._patience.isActive():
            self._patience.start()
        self._message.setText({
            VoiceState.STARTING: self.tr("Turning on the microphone…"),
            VoiceState.TRANSCRIBING: self.tr("Turning speech into text…"),
            VoiceState.FAILED: self._session.error,
        }.get(state, ""))
        self._message.setStyleSheet(f"color: {COLORS.error if failed else COLORS.muted}")
        self._time.setVisible(recording)
        self._primary.setVisible(recording or failed or finishing)
        self._primary.setEnabled(not finishing)
        self._primary.setText(
            self.tr("Done") if recording or finishing else self.tr("Try again") if self._session.can_resend else self.tr("Record again")
        )
        dismiss = self.tr("Discard this recording (Esc)")
        self._cancel.setToolTip(dismiss)
        self._cancel.setAccessibleName(dismiss)
        self._clock.start() if recording else self._clock.stop()
        self._sync_time()

    def _sync_time(self) -> None:
        if self._session is None or self._session.state is not VoiceState.RECORDING:
            return
        elapsed = int(self._session.seconds)
        remaining = MAX_SECONDS - elapsed
        self._time.setText(
            self.tr("{seconds} s left").format(seconds=max(0, remaining)) if remaining <= _COUNTDOWN_SECONDS
            else f"{elapsed // 60}:{elapsed % 60:02}"
        )

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.sync()
        super().changeEvent(event)
