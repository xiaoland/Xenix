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
from .telemetry import BenchmarkTrace


def dispatch_judge(
    trace: BenchmarkTrace,
    assessment: BenchmarkCaseAssessment | None,
    run_status: BenchmarkRunStatus,
    judge_configuration: JudgeConfiguration,
    model_key: str,
) -> JudgeResult:
    try:
        with trace.span(
            "benchmark.judge.evaluate",
            requested=judge_configuration.enabled,
            provider_model=judge_configuration.model_key or "unconfigured",
        ) as event:
            judge_result = _evaluate_judge(
                assessment=assessment,
                run_status=run_status,
                configuration=judge_configuration,
                subject_model_key=model_key,
            )
            event["judge_status"] = judge_result.status.value
    except Exception:
        judge_result = JudgeResult(
            required=bool(assessment and assessment.judge_required),
            status=JudgeStatus.PROVIDER_ERROR,
            provider_model=judge_configuration.model_key,
            independence=judge_independence(
                judge_model_key=judge_configuration.model_key,
                subject_model_key=model_key,
            ),
            summary="judge_dispatch_error",
        )
    return judge_result


def _evaluate_judge(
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
    ready = JudgeResult(
        required=True,
        rubric_id=rubric_id,
        rubric_sha256=rubric_sha256,
        provider_model=configuration.model_key,
        independence=judge_independence(
            judge_model_key=configuration.model_key,
            subject_model_key=subject_model_key,
        ),
    )
    if run_status is not BenchmarkRunStatus.COMPLETED:
        return replace(ready, status=JudgeStatus.BLOCKED, summary="subject_run_not_completed")
    if not assessment.integrity_passed:
        return replace(ready, status=JudgeStatus.BLOCKED, summary="benchmark_integrity_invalid")
    if not assessment.semantic_checks_passed:
        return replace(ready, status=JudgeStatus.BLOCKED, summary="semantic_prerequisite_failed")
    if assessment.judge_input is None:
        return replace(
            ready, status=JudgeStatus.BLOCKED, verdict=SemanticVerdict.INCONCLUSIVE,
            summary="insufficient_semantic_evidence",
        )
    if configuration.setup_error is not None:
        return replace(ready, status=JudgeStatus.INVALID_SETUP, summary=configuration.setup_error)
    if not configuration.enabled:
        return replace(ready, status=JudgeStatus.NOT_CONFIGURED, summary="judge_not_configured")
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
