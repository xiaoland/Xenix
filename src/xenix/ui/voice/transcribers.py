"""Open speech recognition with the user's own provider."""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum
from typing import Protocol

from PySide6.QtCore import QObject, QUrl, Signal, SignalInstance
from PySide6.QtNetwork import QNetworkRequest

from ...services.transcription import TranscriptionSettings
from .realtime import SpeechStream


class VoiceAvailability(StrEnum):
    READY = "ready"
    NEEDS_SETUP = "needs_setup"
    HIDDEN = "hidden"


class Transcriber(Protocol):
    """Run on the GUI thread."""

    @property
    def changed(self) -> SignalInstance: ...

    def availability(self) -> VoiceAvailability: ...

    def open(self, context: Callable[[], str]) -> SpeechStream:
        """Call only while available. The context is read once the service is ready for it."""

    def explain(self, code: str) -> str:
        """Describe a stream failure to the user."""


def open_stream(settings: TranscriptionSettings, context: Callable[[], str], parent: QObject) -> SpeechStream:
    request = QNetworkRequest(QUrl(settings.endpoint))
    if settings.api_key:
        request.setRawHeader(b"Authorization", f"Bearer {settings.api_key}".encode())
    return SpeechStream(request, context, parent)


class ProviderTranscriber(QObject):
    changed = Signal()

    def __init__(self, settings: Callable[[], TranscriptionSettings | None], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._settings = settings

    def availability(self) -> VoiceAvailability:
        return VoiceAvailability.READY if self._settings() is not None else VoiceAvailability.NEEDS_SETUP

    def open(self, context: Callable[[], str]) -> SpeechStream:
        settings = self._settings()
        assert settings is not None
        return open_stream(settings, context, self)

    def explain(self, code: str) -> str:
        match code:
            case "offline" | "interrupted":
                return self.tr("Couldn't reach speech recognition. Check your connection and try again.")
            case "unauthorized":
                return self.tr("Speech recognition rejected the API key. Check it in Settings.")
            case "model_not_found":
                return self.tr("The realtime speech model wasn't found. Check it in Settings.")
            case "rate_limited":
                return self.tr("Too many requests. Try again shortly.")
        return self.tr("Speech recognition failed. Try again, or check the speech model in Settings.")
