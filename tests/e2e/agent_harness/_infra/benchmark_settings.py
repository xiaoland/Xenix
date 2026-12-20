"""Settings selection and effective provider snapshots for a benchmark cell."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
from uuid import uuid4

from xenix.services.ai_settings import AISettings
from xenix.services.embedding_service import EmbeddingSettings
from xenix.services.llm import LLMSettings


from .benchmark_identity import sha256_file


LLM_SETTINGS_PATH_ENV = "XENIX_AGENT_BENCHMARK_LLM_SETTINGS_PATH"
EMBEDDING_SETTINGS_PATH_ENV = "XENIX_AGENT_BENCHMARK_EMBEDDING_SETTINGS_PATH"
JUDGE_LLM_SETTINGS_PATH_ENV = "XENIX_AGENT_BENCHMARK_JUDGE_LLM_SETTINGS_PATH"


class BenchmarkSettingsError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class JudgeConfiguration:
    settings: LLMSettings | None = None
    settings_sha256: str | None = None
    model_key: str | None = None
    setup_error: str | None = None

    @property
    def enabled(self) -> bool:
        return self.settings is not None and self.model_key is not None and self.setup_error is None


def resolve_llm_settings_path(explicit_path: Path | None = None) -> Path:
    if explicit_path is not None:
        return explicit_path
    raw = os.environ.get(LLM_SETTINGS_PATH_ENV, "").strip()
    if not raw:
        raise BenchmarkSettingsError("missing_llm_settings")
    return Path(raw)


def resolve_judge_llm_settings_path(explicit_path: Path | None = None) -> Path:
    if explicit_path is not None:
        return explicit_path
    raw = os.environ.get(JUDGE_LLM_SETTINGS_PATH_ENV, "").strip()
    if not raw:
        raise BenchmarkSettingsError("missing_judge_llm_settings")
    return Path(raw)


def resolve_embedding_settings_path(explicit_path: Path | None = None) -> Path | None:
    if explicit_path is not None:
        return explicit_path
    raw = os.environ.get(EMBEDDING_SETTINGS_PATH_ENV, "").strip()
    return Path(raw) if raw else None


def load_settings_snapshot(path: Path) -> tuple[LLMSettings, str]:
    if not path.is_file():
        raise BenchmarkSettingsError("missing_llm_settings")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and "conversation" in payload and "knowledge" in payload:
            settings = AISettings.model_validate(payload).llm_settings()
        else:
            settings = LLMSettings.model_validate(payload)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        raise BenchmarkSettingsError("invalid_llm_settings") from None
    return settings, sha256_file(path)


def load_embedding_settings_snapshot(path: Path) -> tuple[EmbeddingSettings, str]:
    if not path.is_file():
        raise BenchmarkSettingsError("missing_embedding_settings")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and "conversation" in payload and "knowledge" in payload:
            settings = AISettings.model_validate(payload).embedding_settings()
        else:
            settings = EmbeddingSettings.model_validate(payload)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        raise BenchmarkSettingsError("invalid_embedding_settings") from None
    return settings, sha256_file(path)


def load_judge_configuration(
    *,
    judge_settings_path: Path | None,
    judge_model_key: str | None,
) -> JudgeConfiguration:
    environment_path = os.environ.get(JUDGE_LLM_SETTINGS_PATH_ENV, "").strip()
    requested = judge_settings_path is not None or bool(environment_path) or bool(judge_model_key and judge_model_key.strip())
    if not requested:
        return JudgeConfiguration()
    try:
        resolved_path = resolve_judge_llm_settings_path(judge_settings_path)
        settings, settings_sha256 = load_settings_snapshot(resolved_path)
    except BenchmarkSettingsError as exc:
        return JudgeConfiguration(setup_error=f"judge_{exc.code}")
    selected_model = (judge_model_key or settings.default_fq_model_key).strip()
    setup_error = model_setup_error(settings, selected_model)
    if setup_error is not None:
        return JudgeConfiguration(
            settings_sha256=settings_sha256,
            model_key=selected_model or None,
            setup_error=f"judge_{setup_error}",
        )
    return JudgeConfiguration(
        settings=settings,
        settings_sha256=settings_sha256,
        model_key=selected_model,
    )


def selected_model_key(
    settings: LLMSettings,
    requested_model: str | None = None,
) -> str:
    requested = requested_model.strip() if isinstance(requested_model, str) else ""
    selected = requested or settings.default_fq_model_key.strip()
    if not selected:
        raise BenchmarkSettingsError("missing_default_model")
    return selected


def dry_run_model(
    *,
    settings_path: Path | None = None,
    requested_model: str | None = None,
) -> str:
    resolved_path = resolve_llm_settings_path(settings_path)
    settings, _settings_sha256 = load_settings_snapshot(resolved_path)
    return selected_model_key(settings, requested_model)


def model_setup_error(settings: LLMSettings, model_key: str) -> str | None:
    try:
        provider_key, requested_model = model_key.split("/", 1)
    except ValueError:
        return "invalid_model"
    for provider in settings.providers:
        if provider.key != provider_key:
            continue
        if requested_model not in provider.models:
            return "invalid_model"
        if not provider.api_key.strip():
            return "missing_credentials"
        return None
    return "invalid_model"


def effective_subject_settings(
    settings: LLMSettings,
) -> LLMSettings:
    return settings.model_copy(
        deep=True,
        update={
            "thread_title_fq_model_key": "",
            "turn_completion_guard_fq_model_key": "",
        },
    )


def normalized_harness_variant(value: object) -> str:
    variant = value.strip() if isinstance(value, str) else ""
    if (
        not variant
        or len(variant) > 96
        or any(not (character.isalnum() or character in {"-", "_", "."}) for character in variant)
    ):
        raise BenchmarkSettingsError("invalid_harness_variant")
    return variant


def normalized_invocation_id(value: object) -> str:
    invocation_id = value.strip() if isinstance(value, str) else ""
    if not invocation_id:
        return uuid4().hex
    if (
        len(invocation_id) > 96
        or any(
            not (character.isalnum() or character in {"-", "_", "."})
            for character in invocation_id
        )
    ):
        raise BenchmarkSettingsError("invalid_invocation_id")
    return invocation_id
