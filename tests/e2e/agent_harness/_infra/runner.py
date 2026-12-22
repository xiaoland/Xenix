"""Preflight, isolated dispatch, and report delivery for a benchmark cell."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import tempfile
from uuid import uuid4

from .benchmark_cell import CellIdentity, PreparedCell, run_model_cell
from .benchmark_identity import case_definition_sha256, repository_identity, runtime_sha256, sha256_text
from .benchmark_reporting import BenchmarkRun, persist_result, recover_partial_task
from .benchmark_settings import (
    BenchmarkSettingsError,
    effective_subject_settings,
    load_embedding_settings_snapshot,
    load_judge_configuration,
    load_settings_snapshot,
    normalized_harness_variant,
    normalized_invocation_id,
    resolve_embedding_settings_path,
    resolve_llm_settings_path,
    selected_model_key,
)
from .budgets import (
    BenchmarkBudgetPolicy,
    BenchmarkBudgetSnapshot,
    BenchmarkBudgetStatus,
    IsolatedCallStatus,
    run_isolated_call,
)
from .contracts import (
    AgentHarnessBenchmarkResult,
    BenchmarkCase,
    BenchmarkExecutionMode,
    BenchmarkInputError,
    BenchmarkMetrics,
    BenchmarkRunStatus,
    BenchmarkTraceResult,
)
from .telemetry import load_trace_journal


DEFAULT_OUTPUT_DIRECTORY = Path("build") / "agent-harness-benchmarks"
DEFAULT_BUDGET_POLICY = BenchmarkBudgetPolicy()


@dataclass(frozen=True)
class ModelSelection:
    settings_path: Path | None = None
    model_key: str | None = None


@dataclass(frozen=True)
class BenchmarkOptions:
    subject: ModelSelection
    embedding_settings_path: Path | None = None
    judge: ModelSelection = ModelSelection()
    execution_mode: BenchmarkExecutionMode = BenchmarkExecutionMode.HEADLESS
    output_directory: Path = DEFAULT_OUTPUT_DIRECTORY
    budget_policy: BenchmarkBudgetPolicy = DEFAULT_BUDGET_POLICY


@dataclass(frozen=True)
class BenchmarkInvocation:
    harness_variant: str = "baseline"
    reported_subject_tokens: int = 0
    invocation_id: str | None = None

    @property
    def valid_tokens(self) -> int | None:
        value = self.reported_subject_tokens
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
        return None


_DEFAULT_INVOCATION = BenchmarkInvocation()


def run_benchmark(
    case: BenchmarkCase,
    options: BenchmarkOptions,
    invocation: BenchmarkInvocation = _DEFAULT_INVOCATION,
) -> BenchmarkRun:
    prepared = _prepare_cell(case, options, invocation)
    if isinstance(prepared, AgentHarnessBenchmarkResult):
        return persist_result(options.output_directory, prepared)

    tokens = invocation.valid_tokens
    cell = prepared.identity
    if tokens is None:
        result = cell.invalid("invalid_invocation_token_state")
    elif tokens >= cell.budget_policy.max_reported_invocation_subject_tokens:
        result = _invocation_exhausted(cell, tokens)
    else:
        result = _execute_isolated(prepared)
        # The prior cells' costs govern dispatch only. A finished cell's outcome
        # depends on its own budget.
        result = replace(
            result,
            budget=replace(
                result.budget,
                invocation_reported_subject_tokens=tokens + result.budget.reported_subject_tokens,
            ),
        )
    return persist_result(options.output_directory, result)


def _prepare_cell(
    case: BenchmarkCase,
    options: BenchmarkOptions,
    invocation: BenchmarkInvocation,
) -> PreparedCell | AgentHarnessBenchmarkResult:
    repository = repository_identity()
    cell = CellIdentity(
        case_id=case.case_id,
        execution_mode=options.execution_mode,
        model_key="unresolved",
        report_identity=repository,
        budget_policy=options.budget_policy,
        run_id=uuid4().hex,
    )
    tokens = invocation.valid_tokens or 0
    try:
        variant = normalized_harness_variant(invocation.harness_variant)
        invocation_id = normalized_invocation_id(invocation.invocation_id)
        settings_path = resolve_llm_settings_path(options.subject.settings_path)
        settings, settings_sha256 = load_settings_snapshot(settings_path)
        model_key = selected_model_key(settings, options.subject.model_key)
        effective_settings = effective_subject_settings(settings)
    except BenchmarkSettingsError as exc:
        raw_variant = invocation.harness_variant
        fallback = raw_variant.strip() if isinstance(raw_variant, str) else ""
        unresolved = replace(cell, report_identity=replace(repository, harness_variant=(fallback or "unresolved")[:96]))
        return unresolved.invalid(exc.code, tokens)

    identity = replace(
        repository,
        settings_sha256=settings_sha256,
        effective_settings_sha256=sha256_text(effective_settings.model_dump_json()),
        harness_variant=variant,
        invocation_id=invocation_id,
        case_definition_sha256=case_definition_sha256(case),
        runtime_sha256=runtime_sha256(),
    )
    cell = replace(cell, model_key=model_key, report_identity=identity)
    embedding_path = resolve_embedding_settings_path(options.embedding_settings_path)
    try:
        embedding, embedding_hash = load_embedding_settings_snapshot(embedding_path) if embedding_path else (None, None)
    except BenchmarkSettingsError as exc:
        return cell.invalid(exc.code, tokens)

    judge = load_judge_configuration(
        judge_settings_path=options.judge.settings_path, judge_model_key=options.judge.model_key
    )
    identity = replace(
        identity,
        embedding_settings_sha256=embedding_hash,
        judge_settings_sha256=judge.settings_sha256,
    )
    try:
        fixture_sha256 = case.validate_input()
    except BenchmarkInputError as exc:
        return replace(cell, report_identity=identity).invalid(exc.code, tokens)

    cell = replace(cell, report_identity=replace(identity, fixture_sha256=fixture_sha256))
    return PreparedCell(cell, case, effective_settings, embedding, judge)


def _execute_isolated(request: PreparedCell) -> AgentHarnessBenchmarkResult:
    cell = request.identity
    with tempfile.TemporaryDirectory(
        prefix="xenix-agent-benchmark-parent-", ignore_cleanup_errors=True
    ) as temporary_parent:
        trace_journal = Path(temporary_parent) / f"{cell.run_id}.trace.jsonl"
        outcome = run_isolated_call(
            run_model_cell,
            {
                "request": request,
                "temporary_parent": Path(temporary_parent),
                "trace_journal_path": trace_journal,
            },
            timeout_seconds=cell.budget_policy.max_wall_seconds,
        )
        recovered_trace = BenchmarkTraceResult(
            trace_id=cell.run_id,
            events=load_trace_journal(trace_journal),
        )
    if outcome.status is IsolatedCallStatus.COMPLETED and isinstance(outcome.value, AgentHarnessBenchmarkResult):
        return outcome.value

    timed_out = outcome.status is IsolatedCallStatus.TIMED_OUT
    failure_kind = (
        "process_wall_time_exceeded" if timed_out else outcome.failure_kind or "child_process_failed"
    )
    result = AgentHarnessBenchmarkResult(
        case_id=cell.case_id,
        run_id=cell.run_id,
        provider_model=cell.model_key,
        execution_mode=cell.execution_mode,
        run_status=BenchmarkRunStatus.BUDGET_EXCEEDED if timed_out else BenchmarkRunStatus.RUNTIME_ERROR,
        subject_metrics=BenchmarkMetrics(),
        budget=BenchmarkBudgetSnapshot(
            status=BenchmarkBudgetStatus.EXCEEDED if timed_out else BenchmarkBudgetStatus.NOT_EVALUATED,
            policy=cell.budget_policy,
            exhaustion_reason=failure_kind if timed_out else None,
        ),
        identity=cell.report_identity,
        failure_kind=failure_kind,
        trace=recovered_trace,
    )
    if outcome.status is not IsolatedCallStatus.COMPLETED:
        return recover_partial_task(result)
    return result


def _invocation_exhausted(cell: CellIdentity, tokens: int) -> AgentHarnessBenchmarkResult:
    reason = "invocation_token_limit_reached"
    return AgentHarnessBenchmarkResult(
        case_id=cell.case_id,
        run_id=cell.run_id,
        provider_model=cell.model_key,
        execution_mode=cell.execution_mode,
        run_status=BenchmarkRunStatus.BUDGET_EXCEEDED,
        subject_metrics=BenchmarkMetrics(),
        budget=BenchmarkBudgetSnapshot(
            status=BenchmarkBudgetStatus.EXCEEDED,
            policy=cell.budget_policy,
            invocation_reported_subject_tokens=tokens,
            exhaustion_reason=reason,
        ),
        identity=cell.report_identity,
        failure_kind=reason,
    )
