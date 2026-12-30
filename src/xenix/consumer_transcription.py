"""Realtime speech recognition through the hosted Xenix AI gateway."""

from __future__ import annotations

from collections.abc import Callable
from time import time
from uuid import uuid4

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtNetwork import QNetworkRequest

from .consumer import ConsumerSession
from .consumer_api import models
from .consumer_api import operations as api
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
        request.setRawHeader(b"X-Request-ID", uuid4().hex.encode())
        # Capture can begin during JWT renewal. SpeechStream buffers until session.updated.
        stream = SpeechStream(None, context, self, server_segments=True)
        # The previous stream can still have a billable receipt after a disconnect.
        stream.allow_automatic_replay = False

        def start(jwt: str) -> None:
            if self._session.active is not active:
                stream.reject("session_invalid")
                return
            request.setRawHeader(b"Authorization", f"Bearer {jwt}".encode())
            stream.start(request)

        def renewed(profile: models.MeResponse) -> None:
            access = profile.gatewayAccess
            if not access or profile.id != active.account.id or access.expiresAt <= time():
                stream.reject("unavailable")
                return
            active.gateway.refreshed = access
            start(access.jwt)

        access = active.gateway.refreshed or active.account.gatewayAccess
        if self._session.gateway_url == self._session.api_url:
            start(active.token)
        elif access and access.expiresAt > time() + 30:
            start(access.jwt)
        else:
            # A gateway JWT expiring does not end the desktop login.
            self._session.send(api.get_me(), renewed, stream.reject, token=active.token, timeout_ms=6000)
        return stream

    def explain(self, code: str) -> str:
        return gateway_message("session_invalid" if code == "unauthorized" else code)
