"""Realtime speech recognition through the hosted Xenix AI gateway."""

from __future__ import annotations

from collections.abc import Callable
from uuid import uuid4

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtNetwork import QNetworkRequest

from .consumer import ConsumerSession
from .consumer_gateway import gateway_message
from .services.transcription import realtime_url
from .ui.voice.realtime import SpeechStream
from .ui.voice.transcribers import VoiceAvailability


class ConsumerTranscriber(QObject):
    changed = Signal()

    def __init__(self, session: ConsumerSession) -> None:
        super().__init__(session)
        self._session = session
        session.changed.connect(self.changed)

    def availability(self) -> VoiceAvailability:
        active = self._session.active
        if active is not None and active.account.transcription:
            return VoiceAvailability.READY
        return VoiceAvailability.HIDDEN

    def open(self, context: Callable[[], str]) -> SpeechStream:
        active = self._session.active
        assert active is not None
        request = QNetworkRequest(QUrl(realtime_url(self._session.gateway_url, "transcription")))
        access = active.gateway.refreshed or active.account.gatewayAccess
        if self._session.gateway_url != self._session.api_url and not access:
            raise ValueError("Missing gateway access")
        request.setRawHeader(b"Authorization", f"Bearer {access.jwt if access else active.token}".encode())
        request.setRawHeader(b"X-Request-ID", uuid4().hex.encode())
        stream = SpeechStream(request, context, self)

        def failed(code: str) -> None:
            if code in {"unauthorized", "session_invalid"}:
                self._session.invalidate(active.token)

        stream.failed.connect(failed)
        return stream

    def explain(self, code: str) -> str:
        return gateway_message("session_invalid" if code == "unauthorized" else code)
