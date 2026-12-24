from __future__ import annotations

import base64
import io
import json
import wave
from array import array
from pathlib import Path

import pytest

from xenix.services.ai_providers import AIProviderConfig
from xenix.services.ai_settings import AISettings, VoiceSettings
from xenix.services.transcription import (
    MAX_TERMS,
    TranscriptionError,
    VoiceVocabulary,
    clean_transcript,
    is_silent,
    recognition_context,
    transcript_from_response,
    transcription_request,
    wav_from_pcm,
)


def _tone(level: int, samples: int = 3_200) -> bytes:
    return array("h", [level, -level] * (samples // 2)).tobytes()


def test_request_uses_the_native_qwen_asr_shape() -> None:
    wav = wav_from_pcm(_tone(1_000))
    body = transcription_request("qwen3-asr-flash", wav, "XGBoost\n销售额")

    system, user = body["messages"]
    assert system == {"role": "system", "content": [{"type": "text", "text": "XGBoost\n销售额"}]}
    data = user["content"][0]["input_audio"]["data"]
    assert base64.b64decode(data.removeprefix("data:audio/wav;base64,")) == wav
    assert "language" not in body["asr_options"]
    with wave.open(io.BytesIO(wav)) as audio:
        assert (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) == (1, 2, 16_000)


def test_request_without_context_has_only_audio() -> None:
    assert [message["role"] for message in transcription_request("m", b"", "")["messages"]] == ["user"]


@pytest.mark.parametrize("payload", [b"", b"{}", b'{"choices": []}', b'{"choices": [{"message": {"content": null}}]}'])
def test_malformed_response_is_an_error(payload: bytes) -> None:
    with pytest.raises(TranscriptionError):
        transcript_from_response(payload)


def test_response_text() -> None:
    assert transcript_from_response(json.dumps({"choices": [{"message": {"content": "你好"}}]}).encode()) == "你好"


@pytest.mark.parametrize(("heard", "written"), [
    ("用 xg boost 跑一下", "用 XGBoost 跑一下"),
    ("用Xgboost跑一下", "用XGBoost跑一下"),
    ("看 g m v 和 GMV", "看 g m v 和 GMV"),
    ("open ai 的接口", "OpenAI 的接口"),
    ("qwen 3 模型", "Qwen3 模型"),
    ("gmvs stay", "gmvs stay"),
])
def test_vocabulary_restores_the_users_spelling(heard: str, written: str) -> None:
    assert VoiceVocabulary(terms=["XGBoost", "GMV", "OpenAI", "Qwen3"]).restore_spelling(heard) == written


def test_echoed_word_list_counts_as_silence() -> None:
    vocabulary = VoiceVocabulary(terms=["XGBoost", "复购率", "Xenix"])
    context = recognition_context(vocabulary.terms, [])
    assert clean_transcript("XGBoost，复购率，Xenix。", context, vocabulary) == ""
    assert clean_transcript("复购率", context, vocabulary) == "复购率"


def test_user_terms_win_the_context_budget() -> None:
    context = recognition_context(["重要词"], ["重要词", "x" * 49, *(f"column {index:04}" for index in range(1_000))])
    lines = context.split("\n")
    assert lines[:2] == ["重要词", "column 0000"]
    assert len(context) <= 4_000


def test_vocabulary_round_trip_and_recovery(tmp_path: Path) -> None:
    path = tmp_path / "config" / "voice.json"
    assert VoiceVocabulary.load(path).terms == []
    VoiceVocabulary.from_text("  Xenix \n\n复购  率\nXenix\n" + "x" * 65).save(path)
    assert VoiceVocabulary.load(path).terms == ["Xenix", "复购 率"]
    path.write_text("broken", encoding="utf-8")
    assert VoiceVocabulary.load(path).terms == []


def test_a_full_vocabulary_keeps_the_newest_word() -> None:
    full = VoiceVocabulary(terms=[f"term {index}" for index in range(MAX_TERMS)])
    updated = full.with_term("new")
    assert updated.terms[0] == "new"
    assert len(updated.terms) == MAX_TERMS


def test_silence_ignores_length_but_hears_one_quiet_word() -> None:
    assert is_silent(bytes(64_000))
    assert is_silent(_tone(20))
    assert not is_silent(bytes(64_000) + _tone(400, 640) + bytes(64_000))


def test_settings_fall_back_to_the_first_published_model() -> None:
    providers = [
        AIProviderConfig(key="chat", models=["a"]),
        AIProviderConfig(
            key="speech", base_url="https://speech.example/compatible-mode/v1", transcription_models=["one", "two"],
        ),
    ]
    assert AISettings(providers=providers[:1]).transcription_settings() is None
    chosen = AISettings(providers=providers, voice=VoiceSettings(fq_model_key="speech/two")).transcription_settings()
    assert chosen is not None and chosen.model == "two"
    assert chosen.endpoint == "https://speech.example/compatible-mode/v1/chat/completions"
    missing = AISettings(providers=providers, voice=VoiceSettings(fq_model_key="gone/x")).transcription_settings()
    assert missing is not None and missing.model == "one"
