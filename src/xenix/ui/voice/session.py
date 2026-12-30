"""The life of one spoken message, from microphone to text."""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum

from PySide6.QtCore import QObject, QTimer, Signal

from ...services.transcription import BYTES_PER_SECOND, MAX_SECONDS, is_silent
from .realtime import SpeechStream
from .recorder import MicrophoneRecorder, request_microphone
from .transcribers import Transcriber, VoiceAvailability

# Every partial result starts this over.
_REPLY_TIMEOUT_MS = 20_000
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
    """Words arrive while the user talks. The recording stays in memory until they are final.

    A connection lost mid-sentence doesn't interrupt the speaker: the whole recording is recognized again at the end.
    """

    changed = Signal()
    level_changed = Signal(float)
    # Confirmed words, then a tentative tail that the next signal may rewrite.
    heard = Signal(str, str)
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
        self._recorder.captured.connect(self._captured)
        self._recorder.failed.connect(self._recorder_failed)
        self._context: Callable[[], str] = str
        self._clean: Callable[[str], str] = str.strip
        self._pcm = b""
        self._attempt = 0
        self._stream: SpeechStream | None = None
        self._timeout = QTimer(self, singleShot=True, interval=_REPLY_TIMEOUT_MS)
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
        """Read the context only once connected, so slow lookups never delay the first word."""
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
                self._stream = self._open(live=True)
            else:
                self._fail(self.tr("No microphone was found. Connect one and try again."))

        request_microphone(self, permitted)

    def finish(self) -> None:
        if self.state is not VoiceState.RECORDING:
            return
        # Stopping delivers the last captured audio to the stream first.
        self._pcm = self._recorder.stop()
        if len(self._pcm) > BYTES_PER_SECOND and not any(self._pcm):
            # Systems deliver exact zeros instead of an error while microphone access is blocked.
            self._give_up(self.tr("No sound came from the microphone. Check it, or choose another in Settings."))
        elif len(self._pcm) < _MIN_SECONDS * BYTES_PER_SECOND or is_silent(self._pcm):
            self._no_speech()
        elif self._stream is None:
            self._replay()
        else:
            self._enter(VoiceState.TRANSCRIBING)
            self._timeout.start()
            self._stream.finish()

    def retry(self) -> None:
        if self.can_resend:
            if self._transcriber.availability() is VoiceAvailability.READY:
                self._replay()
        elif self.state is VoiceState.FAILED:
            self.start(self._context, self._clean)

    def cancel(self) -> None:
        """Drop the recording and everything heard from it."""
        if self.state is VoiceState.IDLE:
            return
        self._attempt += 1
        self._recorder.stop()
        self._close_stream()
        self._pcm = b""
        self._enter(VoiceState.IDLE)

    def _replay(self) -> None:
        self._enter(VoiceState.TRANSCRIBING)
        self._timeout.start()
        self._stream = self._open(live=False)
        self._stream.send(self._pcm)
        self._stream.finish()

    def _open(self, *, live: bool) -> SpeechStream:
        stream = self._transcriber.open(self._context)

        def heard(confirmed: str, tentative: str) -> None:
            if self.state is VoiceState.TRANSCRIBING:
                self._timeout.start()
            # A replay starts over from the first word. Leave what is on screen until its final text is ready.
            if live:
                self.heard.emit(confirmed, tentative)

        def finished(text: str) -> None:
            self._timeout.stop()
            self._stream = None
            text = self._clean(text)
            if not text:
                self._no_speech()
                return
            self._pcm = b""
            # Listeners still need to know which recording this text belongs to.
            self.transcribed.emit(text)
            self._enter(VoiceState.IDLE)

        def failed(code: str) -> None:
            self._timeout.stop()
            self._stream = None
            if live and stream.ready and stream.allow_automatic_replay:
                # Keep listening.
                if self.state is VoiceState.TRANSCRIBING:
                    self._replay()
                return
            if self.state is VoiceState.RECORDING:
                self._pcm = self._recorder.stop()
            self._fail(self._transcriber.explain(code))

        stream.heard.connect(heard)
        stream.finished.connect(finished)
        stream.failed.connect(failed)
        return stream

    def _close_stream(self) -> None:
        self._timeout.stop()
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.abort()

    def _captured(self, pcm: bytes) -> None:
        if self._stream is not None:
            self._stream.send(pcm)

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
        self._close_stream()
        self._fail(self.tr("Speech recognition took too long. Try again."))

    def _availability_changed(self) -> None:
        if self._stream is not None and self._transcriber.availability() is not VoiceAvailability.READY:
            self._close_stream()
            if self.state is VoiceState.RECORDING:
                self._pcm = self._recorder.stop()
            self._fail(self.tr("Speech recognition is no longer available. Try again after signing in."))

    def _no_speech(self) -> None:
        self._give_up(self.tr("Nothing was heard. Move closer to the microphone and try again."))

    def _give_up(self, message: str) -> None:
        """Fail without anything worth sending again."""
        self._close_stream()
        self._pcm = b""
        self._fail(message)

    def _fail(self, message: str) -> None:
        self._enter(VoiceState.FAILED, message)

    def _enter(self, state: VoiceState, error: str = "") -> None:
        self.state = state
        self.error = error
        self.changed.emit()
