"""Judge eligibility and dispatch from the completed subject assessment."""

from __future__ import annotations

from dataclasses import replace
import json

from xenix.services.llm import FrozenLLMSettingsSource, LLMService

from .contracts import (
    BenchmarkCaseAssessment,
    BenchmarkRunStatus,
    JudgeResult,
    JudgeStatus,
    SemanticVerdict,
)
from .judge import judge_independence, run_judge

from .benchmark_identity import sha256_text
from .benchmark_settings import JudgeConfiguration


def evaluate_judge(
    *,
    assessment: BenchmarkCaseAssessment | None,
    run_status: BenchmarkRunStatus,
    configuration: JudgeConfiguration,
    subject_model_key: str,
) -> JudgeResult:
    if assessment is None:
        return JudgeResult(status=JudgeStatus.BLOCKED, summary="subject_assessment_unavailable")
    if not assessment.judge_required:
        return JudgeResult()
    rubric_id, rubric_sha256 = _judge_rubric_identity(assessment)
    if run_status is not BenchmarkRunStatus.COMPLETED:
        return _blocked_judge_result(
            configuration=configuration,
            subject_model_key=subject_model_key,
            summary="subject_run_not_completed",
            rubric_id=rubric_id,
            rubric_sha256=rubric_sha256,
        )
    if not assessment.integrity_passed:
        return _blocked_judge_result(
            configuration=configuration,
            subject_model_key=subject_model_key,
            summary="benchmark_integrity_invalid",
            rubric_id=rubric_id,
            rubric_sha256=rubric_sha256,
        )
    if not assessment.semantic_checks_passed:
        return _blocked_judge_result(
            configuration=configuration,
            subject_model_key=subject_model_key,
            summary="semantic_prerequisite_failed",
            rubric_id=rubric_id,
            rubric_sha256=rubric_sha256,
        )
    if assessment.judge_input is None:
        return _blocked_judge_result(
            configuration=configuration,
            subject_model_key=subject_model_key,
            summary="insufficient_semantic_evidence",
            verdict=SemanticVerdict.INCONCLUSIVE,
            rubric_id=rubric_id,
            rubric_sha256=rubric_sha256,
        )
    if configuration.setup_error is not None:
        return JudgeResult(
            required=True,
            rubric_id=rubric_id,
            rubric_sha256=rubric_sha256,
            status=JudgeStatus.INVALID_SETUP,
            provider_model=configuration.model_key,
            independence=judge_independence(
                judge_model_key=configuration.model_key,
                subject_model_key=subject_model_key,
            ),
            summary=configuration.setup_error,
        )
    if not configuration.enabled:
        return JudgeResult(
            required=True,
            rubric_id=rubric_id,
            rubric_sha256=rubric_sha256,
            status=JudgeStatus.NOT_CONFIGURED,
            provider_model=configuration.model_key,
            independence=judge_independence(
                judge_model_key=configuration.model_key,
                subject_model_key=subject_model_key,
            ),
            summary="judge_not_configured",
        )
    judge_llm = LLMService(FrozenLLMSettingsSource(configuration.settings))
    return replace(
        run_judge(
            llm=judge_llm,
            judge_input=assessment.judge_input,
            judge_model_key=configuration.model_key,
            subject_model_key=subject_model_key,
        ),
        required=True,
        rubric_id=rubric_id,
        rubric_sha256=rubric_sha256,
    )


def _blocked_judge_result(
    *,
    configuration: JudgeConfiguration,
    subject_model_key: str,
    summary: str,
    verdict: SemanticVerdict = SemanticVerdict.NOT_EVALUATED,
    rubric_id: str | None = None,
    rubric_sha256: str | None = None,
) -> JudgeResult:
    return JudgeResult(
        required=True,
        rubric_id=rubric_id,
        rubric_sha256=rubric_sha256,
        status=JudgeStatus.BLOCKED,
        verdict=verdict,
        provider_model=configuration.model_key,
        independence=judge_independence(
            judge_model_key=configuration.model_key,
            subject_model_key=subject_model_key,
        ),
        summary=summary,
    )


def _judge_rubric_identity(
    assessment: BenchmarkCaseAssessment,
) -> tuple[str | None, str | None]:
    judge_input = assessment.judge_input
    if judge_input is None:
        return None, None
    rubric = judge_input.rubric
    payload = json.dumps(
        {
            "rubric_id": rubric.rubric_id,
            "score_dimensions": list(rubric.score_dimensions),
            "allowed_reason_codes": list(rubric.allowed_reason_codes),
            **({"scoring_guidance": list(rubric.scoring_guidance)} if rubric.scoring_guidance else {}),
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return rubric.rubric_id, sha256_text(payload)


def semantic_verdict(
    *,
    assessment: BenchmarkCaseAssessment | None,
    run_status: BenchmarkRunStatus,
) -> SemanticVerdict:
    if run_status is not BenchmarkRunStatus.COMPLETED or assessment is None:
        return SemanticVerdict.NOT_EVALUATED
    if not assessment.integrity_passed:
        return SemanticVerdict.NOT_EVALUATED
    if not assessment.semantic_checks:
        return SemanticVerdict.NOT_EVALUATED
    if not assessment.semantic_checks_passed:
        return SemanticVerdict.FAIL
    return SemanticVerdict.PASS
