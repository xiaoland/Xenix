"""Voice transcription through the hosted Xenix AI gateway."""

from __future__ import annotations

from collections.abc import Callable
from typing import cast
from uuid import uuid4

from PySide6.QtCore import QObject, Signal

from .consumer import ConsumerSession
from .consumer_api import inputs, models
from .consumer_api._request import Request, request
from .consumer_gateway import gateway_message
from .services.transcription import transcription_request
from .ui.voice.transcribers import VoiceAvailability

# Uploads and recognition outlast the session's default for small JSON calls.
_TIMEOUT_MS = 90_000


def transcription_operation(wav: bytes, context: str) -> Request[models.TranscriptionResponse]:
    """Transcription shares the Chat Completions endpoint and is selected by its model alias."""
    body = cast(inputs.TranscriptionRequest, transcription_request("transcription", wav, context))
    return request(
        "POST", "/v1/chat/completions", {200: models.TranscriptionResponse},
        headers={"x-request-id": uuid4().hex}, body=body,
    )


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

    def transcribe(
        self, wav: bytes, context: str, success: Callable[[str], None], failure: Callable[[str], None],
    ) -> Callable[[], None]:
        reply = self._session.send(
            transcription_operation(wav, context),
            lambda result: success(result.choices[0].message.content),
            lambda code: failure(gateway_message(code)),
            timeout_ms=_TIMEOUT_MS,
        )
        return reply.abort
