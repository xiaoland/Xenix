"""Realtime speech protocol, custom vocabulary, and loudness checks shared by both desktop editions.

The wire format is the Realtime event stream that Qwen3-ASR already speaks: 16 kHz PCM goes up while the
user talks, and every reply carries confirmed words plus a tentative tail that later replies may rewrite.
"""

from __future__ import annotations

import base64
import math
import re
import sys
from array import array
from collections.abc import Iterable, Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import quote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError as InvalidPayload, field_validator

SAMPLE_RATE = 16_000
SAMPLE_WIDTH = 2
BYTES_PER_SECOND = SAMPLE_RATE * SAMPLE_WIDTH
MAX_SECONDS = 180
AUDIO_CHUNK_BYTES = BYTES_PER_SECOND // 10
# Recognizing minutes of speech in one piece repeats sentences.
_SEGMENT_SECONDS = 30
_SEGMENT_SEARCH_SECONDS = 10
# Shorter pauses split a sentence at every comma. Longer ones delay the moment its words settle.
_PAUSE_MS = 800

VOCABULARY_FILE = "voice_vocabulary.json"
MAX_TERMS = 500
MAX_TERM_LENGTH = 64
_MAX_CONTEXT_CHARS = 4_000
_MAX_HINT_LENGTH = 48

_SILENCE_PEAK_RMS = 90.0
_FRAME_SAMPLES = SAMPLE_RATE // 50


class TranscriptionSettings(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    base_url: str
    api_key: str = Field(default="", repr=False)
    model: str

    @property
    def endpoint(self) -> str:
        base = self.base_url.strip().rstrip("/")
        parts = urlsplit(base)
        if (parts.hostname or "").endswith(".aliyuncs.com"):
            # Model Studio serves realtime models beside its OpenAI-compatible path, on the same host.
            base = f"{parts.scheme}://{parts.netloc}/api-ws"
        return realtime_url(base, self.model)


class VoiceVocabulary(BaseModel):
    """Terms the user wants recognized and spelled exactly as written."""

    terms: list[str] = Field(default_factory=list)

    @field_validator("terms")
    @classmethod
    def _normalize(cls, value: list[str]) -> list[str]:
        cleaned = (" ".join(term.split()) for term in value)
        return list(dict.fromkeys(term for term in cleaned if 0 < len(term) <= MAX_TERM_LENGTH))[:MAX_TERMS]

    @classmethod
    def from_text(cls, text: str) -> VoiceVocabulary:
        return cls(terms=text.splitlines())

    @classmethod
    def load(cls, path: Path) -> VoiceVocabulary:
        try:
            return cls.model_validate_json(path.read_bytes())
        except (OSError, InvalidPayload):
            return cls()

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=path.parent) as directory:
            temporary = Path(directory) / path.name
            temporary.write_text(self.model_dump_json(indent=2), encoding="utf-8")
            temporary.replace(path)

    def with_term(self, term: str) -> VoiceVocabulary:
        """Newest first, so a full list drops its oldest entry rather than the word just added."""
        return VoiceVocabulary(terms=[term, *self.terms])

    def restore_spelling(self, text: str) -> str:
        """Rewrite Latin terms that differ only in case, spaces, or hyphens to the user's spelling."""
        for term in sorted(self.terms, key=len, reverse=True):
            parts = re.findall(r"[A-Za-z]+|[0-9]+", term)
            letters = sum(len(part) for part in parts if part.isalpha())
            if letters < 3 or not re.fullmatch(r"[A-Za-z0-9 \-]+", term):
                continue
            # Allow a break wherever the term itself has one, including inner capitals: XGBoost, "xg boost".
            pieces = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+", term)
            pattern = r"[ \-]?".join(re.escape(piece) for piece in pieces)
            text = re.sub(
                rf"(?<![A-Za-z0-9]){pattern}(?![A-Za-z0-9])", lambda _match, word=term: word, text, flags=re.IGNORECASE,
            )
        return text


def recognition_context(terms: Iterable[str], hints: Iterable[str]) -> str:
    """User terms come first and win the length budget. Hints are names already visible in the conversation."""
    selected: dict[str, None] = {}
    remaining = _MAX_CONTEXT_CHARS
    shortened = (" ".join(hint.split()) for hint in hints)
    for term in (*terms, *(hint for hint in shortened if len(hint) <= _MAX_HINT_LENGTH)):
        if not term or term in selected:
            continue
        remaining -= len(term) + 1
        if remaining < 0:
            break
        selected[term] = None
    return "\n".join(selected)


def realtime_url(base_url: str, model: str) -> str:
    base = base_url.rstrip("/").removesuffix("/v1")
    # http becomes ws and https becomes wss.
    return f"ws{base.removeprefix('http')}/v1/realtime?model={quote(model, safe='')}"


def session_update(context: str, *, live: bool) -> dict[str, Any]:
    """Omit language: naming one language degrades mixed Chinese and English speech.

    Live speech settles at each pause. A finished recording arrives faster than speech, and pause detection
    then drops its ending, so the client marks where each segment ends.
    """
    return {
        "type": "session.update",
        "session": {
            "modalities": ["text"],
            "input_audio_format": "pcm",
            "sample_rate": SAMPLE_RATE,
            "input_audio_transcription": {"corpus": {"text": context}} if context else {},
            "turn_detection": {
                "type": "server_vad", "threshold": 0.0, "silence_duration_ms": _PAUSE_MS,
            } if live else None,
        },
    }


def audio_event(pcm: bytes) -> dict[str, Any]:
    return {"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm).decode("ascii")}


def recording_events(pcm: bytes) -> Iterator[dict[str, Any]]:
    """Everything to send for a finished recording, cut into segments where it is quietest."""
    while pcm:
        end = _segment_end(pcm)
        for start in range(0, end, AUDIO_CHUNK_BYTES):
            yield audio_event(pcm[start:min(end, start + AUDIO_CHUNK_BYTES)])
        yield {"type": "input_audio_buffer.commit"}
        pcm = pcm[end:]
    yield {"type": "session.finish"}


def _segment_end(pcm: bytes) -> int:
    longest = _SEGMENT_SECONDS * BYTES_PER_SECOND
    if len(pcm) <= longest:
        return len(pcm)
    frame = BYTES_PER_SECOND // 10
    starts = range(longest - _SEGMENT_SEARCH_SECONDS * BYTES_PER_SECOND, longest, frame)
    return min(starts, key=lambda start: loudness(pcm[start:start + frame])) + frame // 2


class Transcript:
    """Text of one recording, assembled from recognition events."""

    def __init__(self) -> None:
        self._sentences: dict[str, tuple[str, str]] = {}
        self._completed = 0

    def update(self, event: dict[str, Any]) -> bool:
        """Return whether the event changed the text."""
        # Sentences the client marks itself arrive without an id, one after another.
        key = str(event.get("item_id") or self._completed)
        match event.get("type"):
            case "conversation.item.input_audio_transcription.text":
                sentence = str(event.get("text") or ""), str(event.get("stash") or "")
            case "conversation.item.input_audio_transcription.completed":
                sentence = str(event.get("transcript") or ""), ""
                self._completed += 1
            case _:
                return False
        self._sentences[key] = sentence
        return True

    @property
    def confirmed(self) -> str:
        *earlier, last = self._sentences.values() or [("", "")]
        text = ""
        for sentence in (*("".join(parts) for parts in earlier), last[0]):
            text += joining_space(text, sentence) + sentence
        return text

    @property
    def tentative(self) -> str:
        """Every guess ends with a full stop until more speech arrives, which would flicker while speaking."""
        *_, last = self._sentences.values() or [("", "")]
        draft = last[1].rstrip("。. ")
        return joining_space(self.confirmed, draft) + draft if not last[0] else draft


def joining_space(before: str, text: str) -> str:
    """Separate adjacent Latin words. Chinese and Japanese text joins without a space."""
    latin = before[-1:].isascii() and (before[-1:].isalnum() or before[-1:] in ".,!?;:")
    return " " if before and latin and text[:1].isascii() and text[:1].isalnum() else ""


def clean_transcript(text: str, context: str, vocabulary: VoiceVocabulary) -> str:
    """Return an empty result when the model echoes the word list instead of hearing speech."""
    text = text.strip()
    if len(context.split("\n")) >= 3 and _letters(text) == _letters(context):
        return ""
    return vocabulary.restore_spelling(text)


def _letters(text: str) -> str:
    return "".join(character for character in text.casefold() if character.isalnum())


def _samples(pcm: bytes) -> array[int]:
    samples = array("h")
    samples.frombytes(pcm[:len(pcm) - len(pcm) % SAMPLE_WIDTH])
    if sys.byteorder == "big":
        samples.byteswap()
    return samples


def loudness(pcm: bytes) -> float:
    """Root mean square of signed 16-bit samples."""
    samples = _samples(pcm)
    return math.sqrt(sum(value * value for value in samples) / len(samples)) if samples else 0.0


def is_silent(pcm: bytes) -> bool:
    """Judge the loudest 20 ms frame, so one quiet word in a long pause still counts as speech."""
    samples = _samples(pcm)
    limit = _SILENCE_PEAK_RMS ** 2 * _FRAME_SAMPLES
    return not any(
        sum(value * value for value in samples[start:start + _FRAME_SAMPLES]) > limit
        for start in range(0, len(samples), _FRAME_SAMPLES)
    )
