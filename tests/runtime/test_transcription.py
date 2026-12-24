from __future__ import annotations

import base64
from array import array
from pathlib import Path

import pytest

from xenix.services.ai_providers import AIProviderConfig
from xenix.services.ai_settings import AISettings, VoiceSettings
from xenix.services.transcription import (
    MAX_TERMS,
    Transcript,
    TranscriptionSettings,
    VoiceVocabulary,
    clean_transcript,
    is_silent,
    recognition_context,
    recording_events,
    session_update,
)


def _tone(level: int, samples: int = 3_200) -> bytes:
    return array("h", [level, -level] * (samples // 2)).tobytes()


def _event(kind: str, item: str, **fields: str) -> dict[str, str]:
    return {"type": f"conversation.item.input_audio_transcription.{kind}", "item_id": item, **fields}


def test_session_never_names_a_language() -> None:
    session = session_update("XGBoost\n销售额", live=True)["session"]
    assert session["input_audio_transcription"] == {"corpus": {"text": "XGBoost\n销售额"}}
    assert session_update("", live=False)["session"]["input_audio_transcription"] == {}


@pytest.mark.parametrize(("base_url", "endpoint"), [
    ("https://ws.cn-beijing.maas.aliyuncs.com/compatible-mode/v1", "wss://ws.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime?model=m"),
    ("https://dashscope.aliyuncs.com/compatible-mode/v1/", "wss://dashscope.aliyuncs.com/api-ws/v1/realtime?model=m"),
    ("http://asr.local:8000/v1", "ws://asr.local:8000/v1/realtime?model=m"),
])
def test_realtime_endpoint_follows_the_provider(base_url: str, endpoint: str) -> None:
    assert TranscriptionSettings(base_url=base_url, model="m").endpoint == endpoint


def test_transcript_keeps_every_segment_without_an_id() -> None:
    kind = "conversation.item.input_audio_transcription"
    transcript = Transcript()
    transcript.update({"type": f"{kind}.text", "text": "第一", "stash": "段"})
    transcript.update({"type": f"{kind}.completed", "transcript": "第一段。"})
    transcript.update({"type": f"{kind}.text", "text": "第二", "stash": ""})
    assert transcript.confirmed == "第一段。第二"
    transcript.update({"type": f"{kind}.completed", "transcript": "第二段。"})
    assert transcript.confirmed == "第一段。第二段。"


def test_long_recording_is_cut_where_it_is_quiet() -> None:
    pcm = _tone(1_000, 25 * 16_000) + bytes(16_000) + _tone(1_000, 20 * 16_000)
    events = list(recording_events(pcm))
    assert b"".join(base64.b64decode(event["audio"]) for event in events if "audio" in event) == pcm
    commits = [index for index, event in enumerate(events) if event["type"] == "input_audio_buffer.commit"]
    assert len(commits) == 2
    assert 250 <= commits[0] <= 256
    assert events[-1] == {"type": "session.finish"}


def test_transcript_joins_sentences_and_replaces_guesses() -> None:
    transcript = Transcript()
    assert (transcript.confirmed, transcript.tentative) == ("", "")
    assert transcript.update(_event("text", "1", text="", stash="Show sails."))
    assert (transcript.confirmed, transcript.tentative) == ("", "Show sails")
    transcript.update(_event("completed", "1", transcript="Show sales."))
    transcript.update(_event("text", "2", text="", stash="By"))
    assert (transcript.confirmed, transcript.tentative) == ("Show sales.", " By")
    transcript.update(_event("text", "2", text="By", stash=" region."))
    assert (transcript.confirmed, transcript.tentative) == ("Show sales. By", " region")
    assert not transcript.update({"type": "input_audio_buffer.committed"})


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
    assert chosen.endpoint == "wss://speech.example/compatible-mode/v1/realtime?model=two"
    missing = AISettings(providers=providers, voice=VoiceSettings(fq_model_key="gone/x")).transcription_settings()
    assert missing is not None and missing.model == "one"
