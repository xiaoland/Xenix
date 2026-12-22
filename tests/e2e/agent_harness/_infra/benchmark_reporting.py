"""Persistence and checkpoint recovery for isolated benchmark attempts."""

from __future__ import annotations

from dataclasses import dataclass, replace
import json
from pathlib import Path
from typing import Any


from .contracts import (
    AgentHarnessBenchmarkResult,
    BenchmarkMetrics,
    BenchmarkRunStatus,
    BenchmarkTurnResult,
    TokenUsage,
)
from .budgets import (
    BenchmarkBudgetStatus,
)



@dataclass(frozen=True)
class BenchmarkRun:
    result: AgentHarnessBenchmarkResult
    persisted: bool
    output_path: Path | None = None


def _metrics_from_payload(payload: dict[str, Any]) -> BenchmarkMetrics:
    values = dict(payload)
    usage = values.get("token_usage")
    values["token_usage"] = TokenUsage(**usage) if usage is not None else None
    shape = values.get("terminal_shape")
    values["terminal_shape"] = tuple(shape) if shape is not None else None
    return BenchmarkMetrics(**values)


def recover_partial_task(result: AgentHarnessBenchmarkResult) -> AgentHarnessBenchmarkResult:
    """Retain completed requests and observed cost if the process dies mid-task."""
    events = result.trace.events if result.trace is not None else ()
    turns = []
    metrics = result.subject_metrics
    budget = result.budget
    planned = result.planned_turn_count
    active_turn = 0
    last_budget_event = None
    for event in events:
        attributes = event.attributes
        if event.name == "benchmark.turn.start":
            active_turn = attributes["user_turn"]
            planned = attributes["planned_turn_count"]
        if event.name == "benchmark.turn.checkpoint":
            payload = attributes["result"]
            turns.append(
                BenchmarkTurnResult(
                    index=payload["index"],
                    run_status=BenchmarkRunStatus(payload["run_status"]),
                    failure_kind=payload["failure_kind"],
                    subject_metrics=_metrics_from_payload(payload["subject_metrics"]),
                    delivery_evidence=tuple(payload.get("delivery_evidence", ())),
                    request_text=payload.get("request_text"),
                    attachment_names=tuple(payload.get("attachment_names", ())),
                )
            )
            metrics = _metrics_from_payload(attributes["cumulative_metrics"])
        if "budget" in attributes:
            last_budget_event = event
    if last_budget_event is not None:
        payload = last_budget_event.attributes["budget"]
        budget = replace(
            budget,
            sampling_rounds_admitted=payload["sampling_rounds_admitted"],
            provider_attempts_dispatched=payload["provider_attempts_dispatched"],
            reported_subject_tokens=payload["reported_subject_tokens"],
        )
        if payload["status"] == BenchmarkBudgetStatus.UNVERIFIABLE:
            budget = replace(
                budget,
                status=BenchmarkBudgetStatus.UNVERIFIABLE,
                exhaustion_reason=payload["exhaustion_reason"],
            )
        elif last_budget_event.name == "benchmark.subject.sampling_started":
            budget = replace(
                budget,
                status=BenchmarkBudgetStatus.UNVERIFIABLE,
                exhaustion_reason="interrupted_provider_usage_unavailable",
            )
    if active_turn > len(turns):
        turns.append(
            BenchmarkTurnResult(
                index=active_turn,
                run_status=result.run_status,
                failure_kind=result.failure_kind,
                subject_metrics=BenchmarkMetrics(
                    sampling_round_count=budget.sampling_rounds_admitted - metrics.sampling_round_count,
                ),
            )
        )
        # No complete conversation projection survives this request. Do not
        # mislabel earlier usage/message counts as complete task measurements.
        metrics = replace(
            metrics,
            token_usage=None,
            usage_reported_primary_response_count=None,
            sampling_round_count=budget.sampling_rounds_admitted,
        )
    return replace(result, turns=tuple(turns), planned_turn_count=planned, subject_metrics=metrics, budget=budget)


def persist_result(
    output_directory: Path,
    result: AgentHarnessBenchmarkResult,
) -> BenchmarkRun:
    try:
        output_path = _write_result(output_directory, result)
    except OSError:
        return BenchmarkRun(result=result, persisted=False)
    return BenchmarkRun(result=result, persisted=True, output_path=output_path)


def _write_result(output_directory: Path, result: AgentHarnessBenchmarkResult) -> Path:
    output_directory.mkdir(parents=True, exist_ok=True)
    file_name = "-".join(
        (
            _safe_file_component(result.case_id),
            _safe_file_component(result.provider_model),
            result.run_id,
        )
    ) + ".json"
    destination = output_directory / file_name
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    temporary.write_text(
        json.dumps(result.to_payload(), ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    temporary.replace(destination)
    return destination.resolve()


def _safe_file_component(value: str) -> str:
    safe = "".join(character if character.isalnum() or character in {"-", "_", "."} else "-" for character in value)
    return safe.strip(".-")[:96] or "unknown"
