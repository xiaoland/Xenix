"""The life of one spoken message, from microphone to text."""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum

from PySide6.QtCore import QObject, QTimer, Signal

from ...services.transcription import BYTES_PER_SECOND, MAX_SECONDS, is_silent, wav_from_pcm
from .recorder import MicrophoneRecorder, request_microphone
from .transcribers import Transcriber, VoiceAvailability

_REQUEST_TIMEOUT_MS = 75_000
_MIN_SECONDS = 0.3
# Opening a cold device can block for seconds. Show that it is starting before that happens.
_PAINT_MS = 20


class VoiceState(StrEnum):
    IDLE = "idle"
    STARTING = "starting"
    RECORDING = "recording"
    TRANSCRIBING = "transcribing"
    FAILED = "failed"


class VoiceSession(QObject):
    """A failed request keeps its recording until the user retries, discards it, or records again."""

    changed = Signal()
    level_changed = Signal(float)
    transcribed = Signal(str)

    def __init__(
        self, transcriber: Transcriber, parent: QObject | None = None, *, recorder: MicrophoneRecorder | None = None,
    ) -> None:
        super().__init__(parent)
        self.state = VoiceState.IDLE
        self.error = ""
        self._transcriber = transcriber
        self._recorder = recorder or MicrophoneRecorder(self)
        self._recorder.level_changed.connect(self._heard)
        self._recorder.failed.connect(self._recorder_failed)
        self._context: Callable[[], str] = str
        self._clean: Callable[[str], str] = str.strip
        self._pcm = b""
        self._attempt = 0
        self._cancel_request: Callable[[], None] | None = None
        self._timeout = QTimer(self, singleShot=True, interval=_REQUEST_TIMEOUT_MS)
        self._timeout.timeout.connect(self._timed_out)
        transcriber.changed.connect(self._availability_changed)

    @property
    def active(self) -> bool:
        return self.state is not VoiceState.IDLE

    @property
    def seconds(self) -> float:
        return self._recorder.seconds

    @property
    def can_resend(self) -> bool:
        return self.state is VoiceState.FAILED and bool(self._pcm)

    def start(self, context: Callable[[], str], clean: Callable[[str], str] = str.strip) -> None:
        """Read the context only when sending, so slow lookups never delay the first word."""
        if self.state not in {VoiceState.IDLE, VoiceState.FAILED}:
            return
        self._context = context
        self._clean = clean
        self._pcm = b""
        self._attempt += 1
        attempt = self._attempt
        self._enter(VoiceState.STARTING)

        def permitted(granted: bool) -> None:
            if attempt != self._attempt or self.state is not VoiceState.STARTING:
                return
            if granted:
                QTimer.singleShot(_PAINT_MS, self, open_microphone)
            else:
                self._fail(self.tr("Xenix can't use the microphone. Allow it in System Settings, then try again."))

        def open_microphone() -> None:
            if attempt != self._attempt or self.state is not VoiceState.STARTING:
                return
            if self._recorder.start():
                self._enter(VoiceState.RECORDING)
            else:
                self._fail(self.tr("No microphone was found. Connect one and try again."))

        request_microphone(self, permitted)

    def finish(self) -> None:
        if self.state is not VoiceState.RECORDING:
            return
        pcm = self._recorder.stop()
        if len(pcm) > BYTES_PER_SECOND and not any(pcm):
            # Systems deliver exact zeros instead of an error while microphone access is blocked.
            self._fail(self.tr("No sound came from the microphone. Check it, or choose another in Settings."))
        elif len(pcm) < _MIN_SECONDS * BYTES_PER_SECOND or is_silent(pcm):
            self._no_speech()
        else:
            self._pcm = pcm
            self._send()

    def retry(self) -> None:
        if self.can_resend:
            self._send()
        elif self.state is VoiceState.FAILED:
            self.start(self._context, self._clean)

    def cancel(self) -> None:
        """Drop the recording and ignore any reply still on its way."""
        if self.state is VoiceState.IDLE:
            return
        self._attempt += 1
        self._recorder.stop()
        self._stop_request()
        self._pcm = b""
        self._enter(VoiceState.IDLE)

    def _send(self) -> None:
        self._attempt += 1
        attempt = self._attempt

        def succeeded(text: str) -> None:
            if attempt != self._attempt:
                return
            self._timeout.stop()
            self._cancel_request = None
            text = self._clean(text)
            if not text:
                self._no_speech()
                return
            self._pcm = b""
            # Listeners still need to know which recording this text belongs to.
            self.transcribed.emit(text)
            self._enter(VoiceState.IDLE)

        def failed(message: str) -> None:
            if attempt == self._attempt:
                self._timeout.stop()
                self._cancel_request = None
                self._fail(message)

        self._enter(VoiceState.TRANSCRIBING)
        self._timeout.start()
        cancel = self._transcriber.transcribe(wav_from_pcm(self._pcm), self._context(), succeeded, failed)
        if self.state is VoiceState.TRANSCRIBING and attempt == self._attempt:
            self._cancel_request = cancel

    def _stop_request(self) -> None:
        self._timeout.stop()
        cancel, self._cancel_request = self._cancel_request, None
        if cancel is not None:
            cancel()

    def _heard(self, level: float) -> None:
        if self.state is not VoiceState.RECORDING:
            return
        self.level_changed.emit(level)
        if self.seconds >= MAX_SECONDS:
            self.finish()

    def _recorder_failed(self) -> None:
        # Unplugging a headset shouldn't lose what was already said.
        if self.state is VoiceState.RECORDING:
            self.finish()

    def _timed_out(self) -> None:
        self._attempt += 1
        self._stop_request()
        self._fail(self.tr("Speech recognition took too long. Try again."))

    def _availability_changed(self) -> None:
        if self.state is VoiceState.TRANSCRIBING and self._transcriber.availability() is not VoiceAvailability.READY:
            self._attempt += 1
            self._stop_request()
            self._fail(self.tr("Speech recognition is no longer available. Try again after signing in."))

    def _no_speech(self) -> None:
        self._pcm = b""
        self._fail(self.tr("Nothing was heard. Move closer to the microphone and try again."))

    def _fail(self, message: str) -> None:
        self._enter(VoiceState.FAILED, message)

    def _enter(self, state: VoiceState, error: str = "") -> None:
        self.state = state
        self.error = error
        self.changed.emit()
