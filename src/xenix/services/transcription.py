"""Speech-to-text protocol, custom vocabulary, and audio framing shared by both desktop editions.

The wire format is the OpenAI-compatible Chat Completions request that Qwen3-ASR already accepts:
a system message carries recognition context and one user message carries the audio.
"""

from __future__ import annotations

import base64
import io
import json
import math
import re
import sys
import wave
from array import array
from collections.abc import Iterable
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError as InvalidPayload, field_validator

from ..exceptions import ValidationError

SAMPLE_RATE = 16_000
SAMPLE_WIDTH = 2
BYTES_PER_SECOND = SAMPLE_RATE * SAMPLE_WIDTH
# Qwen3-ASR accepts five minutes and 10 MB. Three minutes stays well inside both limits after Base64.
MAX_SECONDS = 180

VOCABULARY_FILE = "voice_vocabulary.json"
MAX_TERMS = 500
MAX_TERM_LENGTH = 64
_MAX_CONTEXT_CHARS = 4_000
_MAX_HINT_LENGTH = 48

_SILENCE_PEAK_RMS = 90.0
_FRAME_SAMPLES = SAMPLE_RATE // 50


class TranscriptionError(ValidationError):
    """A recognition failure safe to show beside the retained recording."""


class TranscriptionSettings(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    base_url: str
    api_key: str = Field(default="", repr=False)
    model: str

    @property
    def endpoint(self) -> str:
        return f"{self.base_url.strip().rstrip('/').removesuffix('/v1')}/v1/chat/completions"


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


def transcription_request(model: str, wav: bytes, context: str) -> dict[str, Any]:
    """Omit language: naming one language degrades mixed Chinese and English speech."""
    messages: list[dict[str, Any]] = []
    if context:
        messages.append({"role": "system", "content": [{"type": "text", "text": context}]})
    audio = "data:audio/wav;base64," + base64.b64encode(wav).decode("ascii")
    messages.append({"role": "user", "content": [{"type": "input_audio", "input_audio": {"data": audio}}]})
    return {"model": model, "messages": messages, "stream": False, "asr_options": {"enable_itn": True}}


def transcript_from_response(data: bytes) -> str:
    try:
        content = json.loads(data)["choices"][0]["message"]["content"]
    except (ValueError, LookupError, TypeError):
        content = None
    if not isinstance(content, str):
        raise TranscriptionError("Speech recognition returned an invalid response.", error_code="invalid_response")
    return content


def clean_transcript(text: str, context: str, vocabulary: VoiceVocabulary) -> str:
    """Return an empty result when the model echoes the word list instead of hearing speech."""
    text = text.strip()
    if len(context.split("\n")) >= 3 and _letters(text) == _letters(context):
        return ""
    return vocabulary.restore_spelling(text)


def _letters(text: str) -> str:
    return "".join(character for character in text.casefold() if character.isalnum())


def wav_from_pcm(pcm: bytes) -> bytes:
    stream = io.BytesIO()
    with wave.open(stream, "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(SAMPLE_WIDTH)
        output.setframerate(SAMPLE_RATE)
        output.writeframes(pcm)
    return stream.getvalue()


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
