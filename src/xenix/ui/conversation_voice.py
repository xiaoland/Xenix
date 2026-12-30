"""Bind voice input to the conversation whose draft it was spoken for."""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as NotReady
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QKeySequence

from ..services.transcription import VoiceVocabulary, clean_transcript, joining_space, recognition_context
from .conversation.inputs import ThreadInput
from .voice.hold_key import HoldKey
from .voice.recorder import MicrophoneRecorder
from .voice.session import VoiceSession, VoiceState
from .voice.transcribers import Transcriber, VoiceAvailability

if TYPE_CHECKING:
    from .chatbot import ThreadDetailView

# Speaking takes longer than reading a few names. Never hold the recording back for them.
_HINT_WAIT_SECONDS = 0.3


@dataclass(frozen=True)
class VoiceServices:
    transcriber: Transcriber
    vocabulary_path: Path
    microphone_path: Path
    # Names already in the conversation's project and data. Runs on a worker thread.
    hints: Callable[[int | None, int | None], list[str]]


@dataclass
class _Passage:
    """Where one recording's words go, and what they replace."""

    before: str
    replaced: str
    after: str
    written: bool = False


class ConversationVoice(QObject):
    setup_requested = Signal()

    def __init__(
        self, services: VoiceServices, view: ThreadDetailView, current: Callable[[], ThreadInput],
        parent: QObject, *, recorder: MicrophoneRecorder | None = None,
    ) -> None:
        super().__init__(parent)
        self._services = services
        self._view = view
        self._current = current
        self._owner: ThreadInput | None = None
        self._passage: _Passage | None = None
        self._writing = False
        self._sent_context = ""
        self._vocabulary = VoiceVocabulary()
        self._reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="voice-hints")
        recorder = recorder or MicrophoneRecorder(self, choice_path=services.microphone_path)
        self.session = VoiceSession(services.transcriber, self, recorder=recorder)
        composer = view.composer
        composer.voice_bar.bind(self.session)
        composer.voice_bar.cancel_requested.connect(self.session.cancel)
        composer.voice_bar.primary_requested.connect(self._advance)
        composer.voice_requested.connect(self.toggle)
        composer.editor.textChanged.connect(self._typed)
        composer.vocabulary_term_added.connect(self._add_term)
        self._key = HoldKey(view)
        self._key.pressed.connect(self._key_pressed)
        self._key.released_after_hold.connect(self.session.finish)
        self.session.changed.connect(self.sync)
        self.session.heard.connect(self._write_live)
        self.session.transcribed.connect(self._settle)
        services.transcriber.changed.connect(self.sync)
        self.sync()

    def sync(self) -> None:
        """Another conversation's recording stays out of sight, but the microphone remains taken until it ends."""
        if self.session.state is VoiceState.RECORDING:
            self._key.recording_started()
        composer = self._view.composer
        if self.session.state is VoiceState.STARTING and self._passage is None:
            self._passage = _Passage(*composer.draft_around_selection())
        elif not self.session.active or (self.session.state is VoiceState.FAILED and not self.session.can_resend):
            self._restore()
        if not self.session.active:
            self._owner = None
        elsewhere = self._owner is not None and self._owner is not self._current()
        composer.set_voice_available(
            self._services.transcriber.availability() is not VoiceAvailability.HIDDEN,
            enabled=not elsewhere or self.session.state is VoiceState.FAILED,
        )
        here = self._owner is not None and not elsewhere
        composer.set_voice_active(here, writing=here and self._passage is not None)

    def set_shortcut(self, shortcut: str) -> None:
        self._key.set_sequence(QKeySequence.fromString(shortcut, QKeySequence.SequenceFormat.PortableText))

    def toggle(self) -> None:
        if self.session.state is VoiceState.RECORDING:
            self.session.finish()
            return
        if self.session.state not in {VoiceState.IDLE, VoiceState.FAILED} or not self._view.composer.can_start_voice:
            return
        if self._services.transcriber.availability() is VoiceAvailability.NEEDS_SETUP:
            self.setup_requested.emit()
            return
        self._view.clear_operation_notification()
        lane = self._current()
        # Words from a failed recording in another conversation stay in its draft.
        self._passage = None
        self._owner = lane
        hints = self._reader.submit(self._services.hints, lane.controller.thread_id, lane.project_id)
        attachments = [
            state.label or Path(state.path).name for state in self._view.composer.attachment_states.values()
        ]
        self.session.start(lambda: self._context(attachments, hints), self._clean)
        self._view.composer.editor.setFocus()

    def lane_changed(self) -> None:
        """Leaving the conversation finishes the sentence. Its text goes to the draft that was left."""
        if self._owner is not None and self._owner is not self._current():
            self.leave()
        self.sync()

    def leave(self, _page: int = 0) -> None:
        """Never keep listening behind another page."""
        if self.session.state is VoiceState.STARTING:
            self.session.cancel()
        else:
            self.session.finish()

    def forget(self, lane: ThreadInput | None) -> None:
        if lane is not None and lane is self._owner:
            self.session.cancel()

    def shutdown(self) -> None:
        self.session.cancel()
        self._reader.shutdown(wait=False, cancel_futures=True)

    def _key_pressed(self) -> None:
        if self.session.can_resend and self._owner is self._current():
            self.session.retry()
        else:
            self.toggle()

    def _advance(self) -> None:
        if self.session.state is VoiceState.RECORDING:
            self.session.finish()
        else:
            self.session.retry()
        self._view.composer.editor.setFocus()

    def _context(self, attachments: list[str], hints: Future[list[str]]) -> str:
        try:
            names = hints.result(timeout=_HINT_WAIT_SECONDS)
        except NotReady:
            names = []
        except Exception:
            logging.getLogger(__name__).exception("Unable to read names for speech recognition")
            names = []
        self._vocabulary = VoiceVocabulary.load(self._services.vocabulary_path)
        self._sent_context = recognition_context(self._vocabulary.terms, [*attachments, *names])
        return self._sent_context

    def _clean(self, text: str) -> str:
        return clean_transcript(text, self._sent_context, self._vocabulary)

    def _write_live(self, confirmed: str, tentative: str) -> None:
        # The boundary can fall inside a word, so leave the spacing between both parts alone.
        self._write(
            self._vocabulary.restore_spelling(confirmed.lstrip()), self._vocabulary.restore_spelling(tentative),
        )

    def _write(self, text: str, tentative: str = "") -> None:
        passage = self._passage
        if passage is None or not (text or tentative):
            return
        lead = joining_space(passage.before, text + tentative)
        self._replace(passage, lead + text, tentative, joining_space(text + tentative, passage.after))

    def _settle(self, text: str) -> None:
        self._write(text)
        self._passage = None

    def _restore(self) -> None:
        """Nothing heard is kept, so the draft goes back to what the user had."""
        passage, self._passage = self._passage, None
        if passage is not None and passage.written:
            self._replace(passage, passage.replaced)

    def _replace(self, passage: _Passage, text: str, tentative: str = "", tail: str = "") -> None:
        lane = self._owner
        if lane is self._current():
            self._writing = True
            try:
                self._view.composer.write_between(
                    passage.before, passage.after, text, tentative, tail, first=not passage.written,
                )
            finally:
                self._writing = False
        elif lane is not None:
            lane.draft_text = passage.before + text + tentative + tail + passage.after
        passage.written = True

    def _typed(self) -> None:
        """Typing instead of recording again dismisses a failure that has nothing left to resend."""
        if self._writing:
            return
        if self.session.state is VoiceState.FAILED and not self.session.can_resend and self._owner is self._current():
            self.session.cancel()

    def _add_term(self, term: str) -> None:
        vocabulary = VoiceVocabulary.load(self._services.vocabulary_path).with_term(term)
        try:
            vocabulary.save(self._services.vocabulary_path)
        except OSError as exc:
            self._view.show_operation_error(str(exc))
            return
        self._view.show_operation_status(
            self.tr("“{term}” was added to your voice dictionary.").format(term=" ".join(term.split()))
        )
