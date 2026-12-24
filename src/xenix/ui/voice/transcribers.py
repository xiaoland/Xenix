"""Send one recording to the user's own speech recognition provider."""

from __future__ import annotations

import json
from collections.abc import Callable
from enum import StrEnum
from typing import Protocol

from PySide6.QtCore import QObject, QUrl, Signal, SignalInstance
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from ...services.transcription import (
    TranscriptionError,
    TranscriptionSettings,
    transcript_from_response,
    transcription_request,
)


class VoiceAvailability(StrEnum):
    READY = "ready"
    NEEDS_SETUP = "needs_setup"
    HIDDEN = "hidden"


class Transcriber(Protocol):
    """Run on the GUI thread. The returned function cancels the request and suppresses both callbacks."""

    @property
    def changed(self) -> SignalInstance: ...

    def availability(self) -> VoiceAvailability: ...

    def transcribe(
        self, wav: bytes, context: str, success: Callable[[str], None], failure: Callable[[str], None],
    ) -> Callable[[], None]: ...


class ProviderTranscriber(QObject):
    changed = Signal()

    def __init__(self, settings: Callable[[], TranscriptionSettings | None], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._settings = settings
        self._network: QNetworkAccessManager | None = None

    def availability(self) -> VoiceAvailability:
        return VoiceAvailability.READY if self._settings() is not None else VoiceAvailability.NEEDS_SETUP

    def transcribe(
        self, wav: bytes, context: str, success: Callable[[str], None], failure: Callable[[str], None],
    ) -> Callable[[], None]:
        settings = self._settings()
        if settings is None:
            failure(self.tr("Choose a speech recognition model in Settings."))
            return lambda: None
        if self._network is None:
            self._network = QNetworkAccessManager(self)
        request = QNetworkRequest(QUrl(settings.endpoint))
        # A redirect could carry the recording and the key to another host.
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute, QNetworkRequest.RedirectPolicy.ManualRedirectPolicy,
        )
        request.setRawHeader(b"Content-Type", b"application/json")
        if settings.api_key:
            request.setRawHeader(b"Authorization", f"Bearer {settings.api_key}".encode())
        body = json.dumps(transcription_request(settings.model, wav, context), ensure_ascii=False).encode()
        reply = self._network.post(request, body)

        def finished() -> None:
            reply.deleteLater()
            if reply.error() == QNetworkReply.NetworkError.OperationCanceledError:
                return
            status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            if status != 200:
                failure(self._failure(status))
                return
            try:
                text = transcript_from_response(bytes(reply.readAll().data()))
            except TranscriptionError:
                failure(self.tr("Speech recognition returned an unexpected response. Check the model in Settings."))
                return
            success(text)

        reply.finished.connect(finished)
        return reply.abort

    def _failure(self, status: int | None) -> str:
        if not status:
            return self.tr("Couldn't reach speech recognition. Check your connection and try again.")
        if status in {401, 403}:
            return self.tr("Speech recognition rejected the API key. Check it in Settings.")
        if status == 404:
            return self.tr("The speech recognition model wasn't found. Check it in Settings.")
        if status == 429:
            return self.tr("Too many requests. Try again shortly.")
        return self.tr("Speech recognition failed (HTTP {status}). Try again.").format(status=status)
