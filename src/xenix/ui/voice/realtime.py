"""One realtime recognition connection. Audio goes up while text comes back."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterator
from typing import Any

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtNetwork import QAbstractSocket, QNetworkRequest
from PySide6.QtWebSockets import QWebSocket

from ...services.transcription import AUDIO_CHUNK_BYTES, Transcript, audio_event, recording_events, session_update

# The service loses words when audio arrives much faster than this.
_LIVE_CATCH_UP_MS = 25
_REPLAY_MS = 5
_CONNECT_TIMEOUT_MS = 10_000
# In a long sentence, words arrive in bursts two seconds apart. Spread each burst out so that text keeps flowing.
_BURST_MS = 1_000
_SLOWEST_LETTER_MS = 80


class SpeechStream(QObject):
    """Accept audio before the connection is ready, so the first words are never lost.

    Exactly one of finished and failed is emitted, unless the stream is aborted first.
    """

    allow_automatic_replay = True
    opened = Signal()
    heard = Signal(str, str)
    finished = Signal(str)
    failed = Signal(str)

    def __init__(self, request: QNetworkRequest | None, context: Callable[[], str], parent: QObject | None = None, *, server_segments: bool = False) -> None:
        super().__init__(parent)
        self.ready = False
        self._context = context
        self._outbox = bytearray()
        self._recording: Iterator[dict[str, Any]] | None = None
        self._connected = False
        self._finishing = False
        self._over = False
        self._transcript = Transcript()
        self._sender = QTimer(self)
        self._sender.timeout.connect(self._send_chunk)
        self._shown = 0
        self._typist = QTimer(self)
        self._typist.timeout.connect(self._show_letter)
        self._connecting = QTimer(self, singleShot=True, interval=_CONNECT_TIMEOUT_MS)
        self._connecting.timeout.connect(self._dropped)
        self._connecting.start()
        self._socket = QWebSocket(parent=self)
        self._socket.textMessageReceived.connect(self._received)
        self._socket.errorOccurred.connect(self._socket_failed)
        self._socket.connected.connect(self._opened)
        self._socket.disconnected.connect(self._dropped)
        self._request_id = ""
        self._server_segments = server_segments
        if request is not None:
            self.start(request)

    def start(self, request: QNetworkRequest) -> None:
        if not self._over:
            self._request_id = bytes(request.rawHeader("X-Request-ID").data()).decode(errors="replace")
            self._socket.open(request)

    def reject(self, code: str) -> None:
        self._fail(code)

    def send(self, pcm: bytes) -> None:
        self._outbox.extend(pcm)
        self._pump()

    def finish(self) -> None:
        """No more audio follows. The final text arrives once everything sent has been recognized."""
        self._finishing = True
        self._pump()

    def abort(self) -> None:
        if not self._over:
            self._close()

    def _close(self) -> None:
        self._over = True
        for timer in (self._sender, self._typist, self._connecting):
            timer.stop()
        self._socket.abort()
        self.deleteLater()

    def _fail(self, code: str) -> None:
        if not self._over:
            logging.getLogger(__name__).warning(
                "Speech request=%s code=%s connected=%s ready=%s pending_bytes=%d socket=%s close=%s reason=%s",
                self._request_id, code, self._connected, self.ready, len(self._outbox),
                self._socket.errorString(), self._socket.closeCode(), self._socket.closeReason(),
            )
            self._close()
            self.failed.emit(code)

    def _opened(self) -> None:
        self._connected = True

    def _dropped(self) -> None:
        # A service that hangs up or stays silent before the session starts doesn't serve this model.
        self._fail("interrupted" if self.ready else "unavailable" if self._connected else "offline")

    def _socket_failed(self, _error: QAbstractSocket.SocketError) -> None:
        if self._connected:
            self._dropped()
            return
        # Qt reports a refused handshake only as text, and a 401 only by the header that comes with it.
        reason = self._socket.errorString()
        status = re.search(r"\b[45]\d\d\b", reason)
        codes = {"401": "unauthorized", "403": "unauthorized", "404": "model_not_found", "429": "rate_limited"}
        if "WWW-Authenticate" in reason:
            self._fail("unauthorized")
        else:
            unknown = "server_error" if status and status[0].startswith("5") else "unavailable"
            self._fail(codes.get(status[0], unknown) if status else "offline")

    def _received(self, message: str) -> None:
        if self._over:
            return
        try:
            event = json.loads(message)
        except ValueError:
            event = None
        if not isinstance(event, dict):
            self._fail("invalid_response")
            return
        match event.get("type"):
            case "session.created":
                if self._finishing and not self._server_segments:
                    self._recording = recording_events(bytes(self._outbox))
                self._post(session_update(self._context(), live=self._recording is None))
            case "session.updated":
                self.ready = True
                self._connecting.stop()
                self._sender.setInterval(_LIVE_CATCH_UP_MS if self._recording is None else _REPLAY_MS)
                self._pump()
                self.opened.emit()
            case "session.finished":
                self._close()
                self.finished.emit(self._transcript.confirmed)
            case None:
                # Model Studio reports an unknown model without an event type.
                self._fail(str(event.get("code") or ""))
            case "error" | "conversation.item.input_audio_transcription.failed":
                error = event.get("error")
                self._fail(str(error.get("code") or "") if isinstance(error, dict) else "")
            case _:
                if self._transcript.update(event):
                    waiting = len(self._transcript.confirmed + self._transcript.tentative) - self._shown
                    self._typist.setInterval(min(_SLOWEST_LETTER_MS, _BURST_MS // max(1, waiting)))
                    if not self._typist.isActive():
                        self._typist.start()
                if self._recording is not None and str(event["type"]).endswith(".completed"):
                    self._pump()

    def _show_letter(self) -> None:
        confirmed, tentative = self._transcript.confirmed, self._transcript.tentative
        length = len(confirmed + tentative)
        self._shown = min(self._shown + 1, length)
        if self._shown == length:
            self._typist.stop()
        self.heard.emit(confirmed[:self._shown], tentative[:max(0, self._shown - len(confirmed))])

    def _pump(self) -> None:
        if self.ready and not self._over and not self._sender.isActive() and (
            self._finishing or len(self._outbox) >= AUDIO_CHUNK_BYTES
        ):
            self._sender.start()
            self._send_chunk()

    def _send_chunk(self) -> None:
        if self._recording is not None:
            event = next(self._recording, None)
            if event is None:
                self._sender.stop()
            else:
                self._post(event)
                if event["type"] == "input_audio_buffer.commit":
                    # The service drops a segment when more audio follows before its text is final.
                    self._sender.stop()
        elif len(self._outbox) >= AUDIO_CHUNK_BYTES or (self._finishing and self._outbox):
            self._post(audio_event(bytes(self._outbox[:AUDIO_CHUNK_BYTES])))
            del self._outbox[:AUDIO_CHUNK_BYTES]
        else:
            self._sender.stop()
            if self._finishing:
                self._post({"type": "session.finish"})

    def _post(self, event: dict[str, Any]) -> None:
        self._socket.sendTextMessage(json.dumps(event, ensure_ascii=False))
