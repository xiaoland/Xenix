"""Lifecycle and outcomes of one isolated benchmark cell."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import time
from typing import Any

from xenix.config import AppPaths
from xenix.services.embedding_service import EmbeddingSettings
from xenix.services.llm import LLMSettings

from .contracts import (
    AgentHarnessBenchmarkResult,
    BenchmarkCase,
    BenchmarkCaseAssessment,
    BenchmarkCaseContext,
    BenchmarkExecutionMode,
    BenchmarkCasePreparationServices,
    BenchmarkCaseServices,
    BenchmarkIdentity,
    BenchmarkInputError,
    BenchmarkMetrics,
    BenchmarkRunStatus,
    BenchmarkTraceResult,
    BenchmarkTurnObservation,
    BenchmarkTurnResult,
    JudgeResult,
    JudgeStatus,
)
from .budgets import (
    BenchmarkBudgetController,
    BenchmarkBudgetPolicy,
    BenchmarkBudgetSnapshot,
    BenchmarkBudgetStatus,
)
from .judge import judge_independence
from .telemetry import BenchmarkTrace, exception_payload

from .benchmark_judging import evaluate_judge, semantic_verdict
from .benchmark_settings import JudgeConfiguration, model_setup_error
from .benchmark_subject import StreamMeasurements, benchmark_paths, delivery_diagnostics, collect_metrics, incremental_metrics, open_benchmark_cell


@dataclass(frozen=True)
class CellIdentity:
    case_id: str
    execution_mode: BenchmarkExecutionMode
    model_key: str
    report_identity: BenchmarkIdentity
    budget_policy: BenchmarkBudgetPolicy
    run_id: str

    def invalid(self, failure_kind: str, invocation_tokens: int = 0) -> AgentHarnessBenchmarkResult:
        return AgentHarnessBenchmarkResult(
            case_id=self.case_id,
            run_id=self.run_id,
            provider_model=self.model_key,
            execution_mode=self.execution_mode,
            run_status=BenchmarkRunStatus.INVALID_SETUP,
            subject_metrics=BenchmarkMetrics(),
            budget=BenchmarkBudgetSnapshot(
                status=BenchmarkBudgetStatus.NOT_EVALUATED,
                policy=self.budget_policy,
                invocation_reported_subject_tokens=invocation_tokens,
            ),
            identity=self.report_identity,
            failure_kind=failure_kind,
        )


@dataclass(frozen=True)
class PreparedCell:
    identity: CellIdentity
    case: BenchmarkCase
    settings: LLMSettings
    embedding_settings: EmbeddingSettings | None
    judge: JudgeConfiguration


def run_model_cell(
    request: PreparedCell,
    temporary_parent: Path,
    trace_journal_path: Path,
) -> AgentHarnessBenchmarkResult:
    identity = request.identity
    trace = BenchmarkTrace(identity.run_id, trace_journal_path)
    setup_error = model_setup_error(request.settings, identity.model_key)
    if setup_error is not None:
        return replace(
            identity.invalid(setup_error),
            trace=BenchmarkTraceResult(trace_id=trace.trace_id, events=trace.events),
        )

    execution = _CellExecution(request, trace)
    with tempfile.TemporaryDirectory(
        prefix="cell-", dir=temporary_parent, ignore_cleanup_errors=True
    ) as temporary_root:
        execution.run(benchmark_paths(Path(temporary_root) / "runtime"))
        judge = execution.judge()
    return execution.result(judge)


class _CellExecution:
    def __init__(self, request: PreparedCell, trace: BenchmarkTrace) -> None:
        self.request = request
        self.trace = trace
        self.budget = BenchmarkBudgetController(request.identity.budget_policy)
        self.measurements = StreamMeasurements()
        self.metrics = BenchmarkMetrics()
        self.status = BenchmarkRunStatus.COMPLETED
        self.failure_kind: str | None = None
        self.assessment: BenchmarkCaseAssessment | None = None
        self.turns: list[BenchmarkTurnObservation] = []
        self.planned_turn_count: int | None = None
        self.cell: Any | None = None
        self.services: BenchmarkCaseServices | None = None
        self.thread_id: int | None = None
        self.turn_seconds = 0.0
        self.total_retries = 0

    def run(self, paths: AppPaths) -> None:
        try:
            self._open(paths)
            self._run_submissions(paths)
            run_dataset_ids = (
                frozenset(dataset.id for dataset in self.cell.datasets.list_datasets())
                - self.before_dataset_ids
            )
            self._record_subject_outcome(run_dataset_ids)
            self._assess(paths, run_dataset_ids)
        except Exception as exc:
            self.status = BenchmarkRunStatus.RUNTIME_ERROR
            self.failure_kind = _exception_kind(exc)
        finally:
            self._close()
        budget = self.budget.snapshot()
        if self.status is BenchmarkRunStatus.COMPLETED and budget.status is BenchmarkBudgetStatus.UNVERIFIABLE:
            self.status = BenchmarkRunStatus.MEASUREMENT_ERROR
            self.failure_kind = budget.exhaustion_reason

    def _open(self, paths: AppPaths) -> None:
        case = self.request.case
        identity = self.request.identity
        model_key = identity.model_key
        run_id = identity.run_id
        execution_mode = identity.execution_mode
        settings = self.request.settings
        embedding_settings = self.request.embedding_settings
        with self.trace.span(
            "benchmark.cell.open",
            execution_mode=execution_mode.value,
            provider_model=model_key,
            runtime_home=str(paths.home),
        ):
            self.cell = open_benchmark_cell(
                execution_mode=execution_mode,
                paths=paths,
                settings=settings,
                embedding_settings=embedding_settings,
                budget=self.budget,
            )
        self.services = BenchmarkCaseServices(
            datasets=self.cell.datasets,
            artifacts=self.cell.artifacts,
            models=self.cell.models,
        )
        self.cell.llm.trace = self.trace
        with self.trace.span("benchmark.case.prepare", case_id=case.case_id) as event:
            self.before_dataset_ids = {
                dataset.id for dataset in self.cell.datasets.list_datasets()
            }
            title = _synthetic_title(case.case_id, model_key, run_id)
            self.thread_id = self.cell.create_thread(title=title, fq_model_key=model_key)
            event["gen_ai.conversation.id"] = self.thread_id
            _prepare_case(
                case=case,
                services=self.cell.preparation_services,
            )

    def _run_submissions(self, paths: AppPaths) -> None:
        case = self.request.case
        model_key = self.request.identity.model_key
        build_submissions = getattr(case, "build_submissions", None)
        submissions = (
            tuple(build_submissions(thread_id=self.thread_id, fq_model_key=model_key))
            if build_submissions
            else (case.build_submission(thread_id=self.thread_id, fq_model_key=model_key),)
        )
        self.planned_turn_count = len(submissions)
        if not submissions:
            raise BenchmarkInputError("task_has_no_submissions")
        for index, submission in enumerate(submissions, start=1):
            self._run_turn(index, submission, paths, build_submissions is not None)
            if self.status is not BenchmarkRunStatus.COMPLETED:
                break
        self.measurements.provider_retry_count = self.total_retries

    def _run_turn(self, index: int, submission: Any, paths: AppPaths, record_request: bool) -> None:
        elapsed = self._execute_submission(index, submission)
        cumulative_metrics = self._measure()
        turn_result = BenchmarkTurnResult(
            index=index,
            run_status=self.status,
            failure_kind=self.failure_kind,
            subject_metrics=incremental_metrics(cumulative_metrics, self.metrics, elapsed),
            request_text=submission.text if record_request else None,
            attachment_names=tuple(Path(item.file_path).name for item in submission.source_attachments)
            if record_request
            else (),
        )
        self._capture_turn(paths, turn_result)
        with self.trace.span("benchmark.turn.checkpoint", user_turn=index) as event:
            event["result"] = self.turns[-1].result.to_payload()
            event["cumulative_metrics"] = cumulative_metrics.to_payload()
            event["budget"] = self.budget.snapshot().to_payload()
            event["planned_turn_count"] = self.planned_turn_count
        self.metrics = cumulative_metrics

    def _execute_submission(self, index: int, submission: Any) -> float:
        case = self.request.case
        model_key = self.request.identity.model_key
        # UI completion flags and attachment capture belong to one request;
        # cumulative usage observations and the production thread belong to the task.
        self.measurements = StreamMeasurements()
        started_at = time.perf_counter()
        with self.trace.span(
            "benchmark.turn.start", user_turn=index, planned_turn_count=self.planned_turn_count
        ):
            pass
        with self.trace.span(
            "benchmark.subject.execute",
            **{
                "user_turn": index,
                "gen_ai.operation.name": "invoke_agent",
                "gen_ai.request.model": model_key,
                "gen_ai.conversation.id": self.thread_id,
            },
        ) as event:
            try:
                self.cell.execute_submission(
                    submission=submission,
                    measurements=self.measurements,
                    case=case,
                    services=self.services,
                )
            except Exception as exc:
                self.status = BenchmarkRunStatus.RUNTIME_ERROR
                self.failure_kind = _exception_kind(exc)
                event["exception"] = exception_payload(exc)
            elapsed = time.perf_counter() - started_at
            self.turn_seconds += elapsed
            self.total_retries += self.measurements.provider_retry_count
            turn_budget = self.budget.snapshot()
            if self.status is BenchmarkRunStatus.COMPLETED and turn_budget.status is BenchmarkBudgetStatus.UNVERIFIABLE:
                self.status = BenchmarkRunStatus.MEASUREMENT_ERROR
                self.failure_kind = turn_budget.exhaustion_reason
            if self.measurements.snapshot is None:
                self.measurements.snapshot = self.cell.harness.get_thread_snapshot(self.thread_id)
            if self.measurements.title_event_count and self.status is BenchmarkRunStatus.COMPLETED:
                self.status = BenchmarkRunStatus.MEASUREMENT_ERROR
                self.failure_kind = "unexpected_title_event"
            event["provider_retry_count"] = self.measurements.provider_retry_count
            event["final_snapshot_seen"] = self.measurements.final_snapshot_seen
            event["run_status"] = self.status.value
            event["failure_kind"] = self.failure_kind
            messages = list(getattr(self.measurements.snapshot, "messages", ()))
            event["final_text"] = str(getattr(messages[-1], "text", "") or "") if messages else ""
        return elapsed

    def _capture_turn(self, paths: AppPaths, turn_result: BenchmarkTurnResult) -> None:
        index = turn_result.index
        case = self.request.case
        evidence = None
        try:
            capture_turn = getattr(case, "capture_turn", None)
            if capture_turn is not None:
                with self.trace.span("benchmark.turn.capture", user_turn=index):
                    evidence = capture_turn(
                        context=BenchmarkCaseContext(
                            snapshot=self.measurements.snapshot,
                            services=self.services,
                            source_state=self.measurements.source_state,
                            runtime_home=paths.home,
                            run_dataset_ids=frozenset(dataset.id for dataset in self.cell.datasets.list_datasets())
                            - self.before_dataset_ids,
                            turns=tuple(self.turns),
                        )
                    )
        except Exception as exc:
            if self.status is BenchmarkRunStatus.COMPLETED:
                self.status = BenchmarkRunStatus.MEASUREMENT_ERROR
                self.failure_kind = _exception_kind(exc)
            turn_result = replace(turn_result, run_status=self.status, failure_kind=self.failure_kind)
        self.turns.append(
            BenchmarkTurnObservation(
                snapshot=deepcopy(self.measurements.snapshot),
                evidence=evidence,
                result=turn_result,
            )
        )
        report_evidence = getattr(evidence, "report_evidence", None)
        if report_evidence is not None:
            self.turns[-1] = replace(
                self.turns[-1], result=replace(turn_result, delivery_evidence=report_evidence(index))
            )

    def _record_subject_outcome(self, run_dataset_ids: frozenset[int]) -> None:
        with self.trace.span("benchmark.subject.outcome") as event:
            event["sampling_responses"] = self.cell.llm.sampling_responses
            messages = list(getattr(self.measurements.snapshot, "messages", []))
            results = {
                message.tool_call_message_id: message
                for message in messages
                if getattr(message, "tool_call_message_id", None)
            }
            event["final_text"] = str(getattr(messages[-1], "text", "") or "") if messages else ""
            event["tool_calls"] = [
                {
                    "name": message.tool_id,
                    "provider_call_id": message.provider_call_id,
                    "arguments": message.arguments_payload,
                    **(
                        {"raw_arguments": message.content_payload["raw_arguments"]}
                        if "raw_arguments" in (message.content_payload or {}) else {}
                    ),
                    "status": getattr(results.get(message.id), "result_status", None),
                    "delivery": delivery_diagnostics(getattr(results.get(message.id), "value_payload", None)),
                    "failure": (
                        results[message.id].value_payload
                        if getattr(results.get(message.id), "result_status", None) == "failed"
                        else None
                    ),
                }
                for message in messages
                if getattr(message, "tool_id", None)
            ]
            event["datasets"] = [
                {"id": dataset.id, "name": dataset.name}
                for dataset in self.cell.datasets.list_datasets()
                if dataset.id in run_dataset_ids
            ]

    def _assess(self, paths: AppPaths, run_dataset_ids: frozenset[int]) -> None:
        case = self.request.case
        try:
            assessment_started_at = time.perf_counter()
            with self.trace.span("benchmark.case.assess", case_id=case.case_id) as event:
                self.assessment = case.assess(
                    context=BenchmarkCaseContext(
                        snapshot=self.measurements.snapshot,
                        source_state=self.measurements.source_state,
                        run_dataset_ids=run_dataset_ids,
                        runtime_home=paths.home,
                        services=self.services,
                        turns=tuple(self.turns),
                    )
                )
                event["semantic_check_count"] = len(self.assessment.semantic_checks)
                event["integrity_check_count"] = len(self.assessment.integrity_checks)
            assessment_seconds = time.perf_counter() - assessment_started_at
            self.metrics = self._measure(assessment_seconds, self.assessment.terminal_shape)
        except Exception as exc:
            if self.status is BenchmarkRunStatus.COMPLETED:
                self.status = BenchmarkRunStatus.MEASUREMENT_ERROR
                self.failure_kind = _exception_kind(exc)
            self._recover_metrics()

    def _measure(self, assessment_seconds: float | None = None, terminal_shape: Any = None) -> BenchmarkMetrics:
        return replace(
            collect_metrics(
                sampling_responses=self.cell.llm.sampling_responses,
                dataset_service=self.cell.datasets,
                snapshot=self.measurements.snapshot,
            ),
            turn_seconds=self.turn_seconds,
            assessment_seconds=assessment_seconds,
            sampling_round_count=self.budget.snapshot().sampling_rounds_admitted,
            provider_retry_count=self.total_retries,
            terminal_shape=terminal_shape,
        )

    def _recover_metrics(self) -> None:
        try:
            self.metrics = self._measure()
        except Exception:
            self.metrics = BenchmarkMetrics(
                turn_seconds=self.turn_seconds,
                sampling_round_count=self.budget.snapshot().sampling_rounds_admitted,
                provider_retry_count=self.measurements.provider_retry_count,
            )

    def _close(self) -> None:
        if self.cell is None:
            return
        self.services = None
        try:
            with self.trace.span("benchmark.cell.close"):
                self.cell.close()
        except Exception as exc:
            if self.status is BenchmarkRunStatus.COMPLETED:
                self.status = BenchmarkRunStatus.RUNTIME_ERROR
                self.failure_kind = _exception_kind(exc)
        if self.assessment is not None:
            self.assessment = replace(
                self.assessment,
                integrity_checks=(
                    *self.assessment.integrity_checks,
                    *self.cell.integrity_checks(),
                ),
            )

    def judge(self) -> JudgeResult:
        judge_configuration = self.request.judge
        model_key = self.request.identity.model_key
        try:
            with self.trace.span(
                "benchmark.judge.evaluate",
                requested=judge_configuration.enabled,
                provider_model=judge_configuration.model_key or "unconfigured",
            ) as event:
                judge_result = evaluate_judge(
                    assessment=self.assessment,
                    run_status=self.status,
                    configuration=judge_configuration,
                    subject_model_key=model_key,
                )
                event["judge_status"] = judge_result.status.value
        except Exception:
            judge_result = JudgeResult(
                required=bool(self.assessment and self.assessment.judge_required),
                status=JudgeStatus.PROVIDER_ERROR,
                provider_model=judge_configuration.model_key,
                independence=judge_independence(
                    judge_model_key=judge_configuration.model_key,
                    subject_model_key=model_key,
                ),
                summary="judge_dispatch_error",
            )
        return judge_result

    def result(self, judge_result: JudgeResult) -> AgentHarnessBenchmarkResult:
        identity = self.request.identity
        case = self.request.case
        run_id = identity.run_id
        model_key = identity.model_key
        execution_mode = identity.execution_mode
        budget_snapshot = self.budget.snapshot()
        return AgentHarnessBenchmarkResult(
            case_id=case.case_id,
            run_id=run_id,
            provider_model=model_key,
            execution_mode=execution_mode,
            run_status=self.status,
            subject_metrics=self.metrics,
            budget=budget_snapshot,
            semantic_verdict=semantic_verdict(assessment=self.assessment, run_status=self.status),
            semantic_checks=self.assessment.semantic_checks if self.assessment is not None else (),
            integrity_checks=self.assessment.integrity_checks if self.assessment is not None else (),
            judge=judge_result,
            identity=identity.report_identity,
            failure_kind=self.failure_kind,
            planned_turn_count=self.planned_turn_count,
            turns=tuple(
                replace(turn.result, semantic_checks=self.assessment.turn_checks[index])
                if self.assessment is not None and index < len(self.assessment.turn_checks) else turn.result
                for index, turn in enumerate(self.turns)
            ),
            trace=BenchmarkTraceResult(
                trace_id=self.trace.trace_id,
                events=self.trace.events,
            ),
        )


def _prepare_case(
    *,
    case: BenchmarkCase,
    services: BenchmarkCasePreparationServices,
) -> None:
    prepare = getattr(case, "prepare", None)
    if prepare is None:
        return
    prepare(services=services)


def _synthetic_title(case_id: str, model_key: str, run_id: str) -> str:
    tested_at = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"benchmark {case_id} {model_key} {tested_at} {run_id[:8]}"[:180]


def _exception_kind(exc: BaseException) -> str:
    for attribute in ("code", "error_code"):
        code = getattr(exc, attribute, None)
        if isinstance(code, str) and code.strip():
            return code.strip()[:80]
    name = exc.__class__.__name__
    return name[:80] if name else "runtime_failure"
