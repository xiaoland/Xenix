"""Capture the chosen microphone as 16 kHz mono PCM."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from PySide6.QtCore import QCoreApplication, QIODevice, QObject, Qt, Signal

from ...services.transcription import SAMPLE_RATE
from .microphones import Microphone, input_device

if TYPE_CHECKING:
    from PySide6.QtMultimedia import QAudioFormat, QAudioSource


def request_microphone(context: QObject, done: Callable[[bool], None]) -> None:
    """Ask macOS once from the packaged app. Elsewhere the first capture triggers any system prompt."""
    app = QCoreApplication.instance()
    if sys.platform != "darwin" or not getattr(sys, "frozen", False) or app is None:
        done(True)
        return
    from PySide6.QtCore import QMicrophonePermission

    permission = QMicrophonePermission()
    status = app.checkPermission(permission)
    if status is Qt.PermissionStatus.Undetermined:
        app.requestPermission(
            permission, context, lambda result: done(result.status() is Qt.PermissionStatus.Granted),
        )
    else:
        done(status is Qt.PermissionStatus.Granted)


class MicrophoneRecorder(QObject):
    """One recording at a time. Audio stays in memory and is never written to disk."""

    level_changed = Signal(float)
    failed = Signal()

    def __init__(self, parent: QObject | None = None, *, choice_path: Path | None = None) -> None:
        super().__init__(parent)
        self._choice_path = choice_path
        self._source: QAudioSource | None = None
        self._format: QAudioFormat | None = None
        self._stream: QIODevice | None = None
        self._raw = bytearray()

    @property
    def seconds(self) -> float:
        if self._format is None:
            return 0.0
        return len(self._raw) / max(1, self._format.sampleRate() * self._format.bytesPerFrame())

    def start(self) -> bool:
        # Loading the media backend is slow, so wait until the user first records.
        from PySide6.QtMultimedia import QAudioFormat, QAudioSource

        self.stop()
        # Read the choice each time so a change in Settings applies to the next recording.
        device = input_device(Microphone.load(self._choice_path) if self._choice_path is not None else Microphone())
        if device.isNull():
            return False
        wanted = QAudioFormat()
        wanted.setSampleRate(SAMPLE_RATE)
        wanted.setChannelCount(1)
        wanted.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        self._format = wanted if device.isFormatSupported(wanted) else device.preferredFormat()
        self._raw.clear()
        self._source = QAudioSource(device, self._format, self)
        self._stream = self._source.start()
        if self._stream is None or self._source.error().value != 0:
            self.stop()
            return False
        self._source.stateChanged.connect(self._check_state)
        self._stream.readyRead.connect(self._read)
        return True

    def stop(self) -> bytes:
        """End capture and return everything heard so far."""
        source, self._source = self._source, None
        if source is None:
            return b""
        self._drain()
        self._stream = None
        source.stop()
        source.deleteLater()
        raw = bytes(self._raw)
        self._raw.clear()
        return _resampled(self._mono(raw), self._format.sampleRate()) if self._format is not None else b""

    def _drain(self) -> bytes:
        chunk = bytes(self._stream.readAll().data()) if self._stream is not None else b""
        self._raw.extend(chunk)
        return chunk

    def _read(self) -> None:
        if self._source is None:
            return
        mono = self._mono(self._drain())
        if mono.size:
            self.level_changed.emit(float(np.sqrt(np.mean(np.square(mono)))))

    def _check_state(self) -> None:
        if self._source is not None and self._source.error().value != 0:
            self.failed.emit()

    def _mono(self, raw: bytes) -> np.ndarray:
        """Decode the device's native samples to floats between -1 and 1."""
        from PySide6.QtMultimedia import QAudioFormat

        assert self._format is not None
        kinds = {
            QAudioFormat.SampleFormat.UInt8: (np.uint8, 128.0, 128.0),
            QAudioFormat.SampleFormat.Int16: (np.int16, 0.0, 32_768.0),
            QAudioFormat.SampleFormat.Int32: (np.int32, 0.0, 2_147_483_648.0),
            QAudioFormat.SampleFormat.Float: (np.float32, 0.0, 1.0),
        }
        dtype, offset, scale = kinds[self._format.sampleFormat()]
        frame = max(1, self._format.bytesPerFrame())
        values = np.frombuffer(raw[:len(raw) - len(raw) % frame], dtype=dtype).astype(np.float32)
        return ((values - offset) / scale).reshape(-1, max(1, self._format.channelCount())).mean(axis=1)


def _resampled(samples: np.ndarray, rate: int) -> bytes:
    if rate != SAMPLE_RATE and samples.size:
        from math import gcd

        from scipy.signal import resample_poly

        factor = gcd(rate, SAMPLE_RATE)
        samples = resample_poly(samples, SAMPLE_RATE // factor, rate // factor)
    return (np.clip(samples, -1.0, 1.0) * 32_767).astype("<i2").tobytes()
