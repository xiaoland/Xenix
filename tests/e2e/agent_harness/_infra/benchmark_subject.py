"""Subject adapters, provider accounting and per-request stream measurements."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Callable, Iterator

from xenix.config import AppPaths, ensure_app_dirs, package_root
from xenix.observability import LLMTokenUsage, LLM_USAGE_JOURNAL_FILE_NAME, LocalLLMUsageObservability
from xenix.services.agent.composition import build_headless_agent_services
from xenix.services.embedding_service import EmbeddingSettings, EmbeddingSettingsService
from xenix.services.knowledge_derivation_service import KnowledgeDerivationService
from xenix.services.knowledge_import_service import KnowledgeImportService
from xenix.services.knowledge_index_service import KnowledgeIndexService
from xenix.services.llm import FrozenLLMSettingsSource, LLMService, LLMSettings
from xenix.services.llm.messages import ToolCallOutputItem
from xenix.services.ml.worker_settings import MLWorkerSettingsService
from xenix.services.storage import StorageBootstrapService
from xenix.services.storage.repositories import KnowledgeRepository

from .contracts import (
    BenchmarkCase,
    BenchmarkExecutionMode,
    BenchmarkCasePreparationServices,
    BenchmarkCaseServices,
    BenchmarkInputError,
    BenchmarkMetrics,
    TokenUsage,
)
from .budgets import (
    BenchmarkBudgetController,
)
from .telemetry import BenchmarkTrace



@dataclass
class StreamMeasurements:
    snapshot: Any | None = None
    source_state: Any | None = None
    source_state_captured: bool = False
    pending_message_ids: set[int] | None = None
    provider_retry_count: int = 0
    title_event_count: int = 0
    final_snapshot_seen: bool = False

    def __post_init__(self) -> None:
        if self.pending_message_ids is None:
            self.pending_message_ids = set()

    def observe(self, event: Any, *, case: BenchmarkCase, services: BenchmarkCaseServices) -> None:
        pending_message_id = getattr(event, "pending_message_id", None)
        if isinstance(pending_message_id, int) and pending_message_id:
            self.pending_message_ids.add(pending_message_id)
        event_kind = getattr(event, "kind", None)
        if event_kind == "connection":
            self.provider_retry_count += 1
        if event_kind == "title":
            self.title_event_count += 1
        snapshot = getattr(event, "snapshot", None)
        if snapshot is not None:
            self.snapshot = snapshot
            if event_kind == "snapshot" and bool(getattr(event, "is_final", False)):
                self.final_snapshot_seen = True
                observe_projection = getattr(case, "observe_projection", None)
                if observe_projection is not None:
                    observe_projection(event.chatbot_events)
            if not self.source_state_captured:
                self.source_state = case.capture_source_state(
                    snapshot=snapshot,
                    services=services,
                )
                self.source_state_captured = True


class _MeteredLLMService(LLMService):
    """Production provider gateway with passive benchmark usage observations."""

    def __init__(
        self,
        settings_source: FrozenLLMSettingsSource,
        budget: BenchmarkBudgetController,
    ) -> None:
        super().__init__(settings_source)
        self._budget = budget
        self.sampling_responses: list[dict[str, Any]] = []
        self.trace: BenchmarkTrace | None = None

    def complete(
        self,
        *,
        fq_model_key: str | None = None,
        messages: list[Any],
        tools: list[Any],
        retry_callback: Callable[[Any], None] | None = None,
        before_provider_request: Callable[[], None] | None = None,
    ) -> Any:
        self._budget.begin_sampling_round()
        self._record_budget("benchmark.subject.sampling_started")
        response = super().complete(
            fq_model_key=fq_model_key,
            messages=messages,
            tools=tools,
            retry_callback=retry_callback,
            before_provider_request=self._count_provider_request(before_provider_request),
        )
        self._observe_response(response)
        return response

    def stream(
        self,
        *,
        fq_model_key: str | None = None,
        messages: list[Any],
        tools: list[Any],
        before_provider_request: Callable[[], None] | None = None,
    ) -> Iterator[Any]:
        self._budget.begin_sampling_round()
        self._record_budget("benchmark.subject.sampling_started")
        for event in super().stream(
            fq_model_key=fq_model_key,
            messages=messages,
            tools=tools,
            before_provider_request=self._count_provider_request(before_provider_request),
        ):
            response = getattr(event, "response", None)
            if response is not None:
                self._observe_response(response)
            yield event

    def _count_provider_request(
        self,
        original: Callable[[], None] | None,
    ) -> Callable[[], None]:
        def observe() -> None:
            if original is not None:
                original()
            self._budget.observe_provider_attempt()

        return observe

    def _observe_response(self, response: Any) -> None:
        usage = LLMTokenUsage.from_payload(getattr(response, "usage_payload", None))
        self.sampling_responses.append({
            "round": self._budget.snapshot().sampling_rounds_admitted,
            "reported_tokens": usage.total_tokens if usage is not None else None,
            "usage": usage.to_payload() if usage is not None else None,
            "tool_calls": [
                {"provider_call_id": item.provider_call_id, "name": item.tool_name}
                for item in response.output_items if isinstance(item, ToolCallOutputItem)
            ],
        })
        self._budget.observe_subject_response(
            usage.total_tokens if usage is not None else None
        )
        self._record_budget("benchmark.subject.usage")

    def _record_budget(self, name: str) -> None:
        if self.trace is not None:
            with self.trace.span(name) as event:
                event["budget"] = self._budget.snapshot().to_payload()


def delivery_diagnostics(value: Any) -> dict[str, Any]:
    """Keep completion evidence locally without copying intermediate tables into reports."""
    facts: dict[str, Any] = {"serialized_bytes": len(json.dumps(value, ensure_ascii=False).encode("utf-8"))}
    if isinstance(value, dict):
        for key in ("timed_out", "task_ids", "ml_task_id", "dataset_id", "result_dataset_id", "artifact_id", "uri"):
            if key in value:
                facts[key] = value[key]
        if "trained_model_ids" in value:
            facts["trained_model_ids"] = value["trained_model_ids"]
            facts["models"] = value.get("models", [])
        result = value.get("result")
        if isinstance(result, dict):
            facts["result"] = delivery_diagnostics(result)
    return facts


class _HeadlessBenchmarkCell:
    """One isolated production-service composition behind the runner contract."""

    def __init__(
        self,
        *,
        paths: AppPaths,
        settings: LLMSettings,
        embedding_settings: EmbeddingSettings | None,
        budget: BenchmarkBudgetController,
    ) -> None:
        self.paths = paths
        self._closed = False
        self._storage = None
        self._knowledge_import = None
        self._knowledge_derivation = None
        self._knowledge_index = None
        self._scheduler = None
        try:
            self._storage = StorageBootstrapService().initialize(paths)
            llm = _MeteredLLMService(FrozenLLMSettingsSource(settings), budget)
            self.llm = llm
            worker_settings = MLWorkerSettingsService(paths)
            embedding_settings_service = EmbeddingSettingsService(paths)
            if embedding_settings is not None:
                embedding_settings_service.save(embedding_settings)
            services = build_headless_agent_services(
                paths=paths,
                session_factory=self._storage.session_factory,
                llm=llm,
                embedding_settings_service=embedding_settings_service,
                ml_worker_settings=worker_settings,
                usage_observability=LocalLLMUsageObservability(
                    paths.logs / LLM_USAGE_JOURNAL_FILE_NAME
                ),
            )
            self._scheduler = services.scheduler
            self._scheduler.start()
            self._knowledge_index = KnowledgeIndexService(
                session_factory=self._storage.session_factory,
                semantic_service=services.knowledge_semantic,
                embedding_service=services.embedding,
                embedding_settings_source=embedding_settings_service,
                start_worker=False,
            )
            self._knowledge_derivation = KnowledgeDerivationService(
                paths=paths,
                session_factory=self._storage.session_factory,
            )
            self._knowledge_import = KnowledgeImportService(
                paths=paths,
                session_factory=self._storage.session_factory,
                artifact_service=services.artifacts,
                knowledge_repository=KnowledgeRepository(),
                canonical_ready_notifier=self._knowledge_derivation.enqueue_generation,
            )
            self.harness = services.harness
            self.datasets = services.datasets
            self.artifacts = services.artifacts
            self.models = services.ml
            self.preparation_services = BenchmarkCasePreparationServices(
                knowledge_import=self._knowledge_import,
                knowledge_derivation=self._knowledge_derivation,
                knowledge_index=self._knowledge_index,
            )
        except Exception:
            self.close()
            raise

    def create_thread(self, *, title: str, fq_model_key: str) -> int:
        snapshot = self.harness.create_thread(
            title=title,
            fq_model_key=fq_model_key,
        )
        return snapshot.thread.id

    def execute_submission(
        self,
        *,
        submission: Any,
        measurements: StreamMeasurements,
        case: BenchmarkCase,
        services: BenchmarkCaseServices,
    ) -> None:
        for event in self.harness.submit_user_turn_stream(submission):
            measurements.observe(event, case=case, services=services)

    def integrity_checks(self) -> tuple[Any, ...]:
        return ()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._scheduler is not None:
            self._scheduler.shutdown()
        if self._knowledge_import is not None:
            self._knowledge_import.shutdown()
        if self._knowledge_derivation is not None:
            self._knowledge_derivation.shutdown()
        if self._knowledge_index is not None:
            self._knowledge_index.shutdown()
        if self._storage is not None:
            self._storage.engine.dispose()


def record_subject_outcome(
    trace: BenchmarkTrace,
    cell: Any,
    snapshot: Any,
    run_dataset_ids: frozenset[int],
) -> None:
    with trace.span("benchmark.subject.outcome") as event:
        event["sampling_responses"] = cell.llm.sampling_responses
        messages = list(getattr(snapshot, "messages", []))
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
            for dataset in cell.datasets.list_datasets()
            if dataset.id in run_dataset_ids
        ]

def open_benchmark_cell(
    *,
    execution_mode: BenchmarkExecutionMode,
    paths: AppPaths,
    settings: LLMSettings,
    embedding_settings: EmbeddingSettings | None,
    budget: BenchmarkBudgetController,
) -> Any:
    if execution_mode is BenchmarkExecutionMode.HEADLESS:
        return _HeadlessBenchmarkCell(
            paths=paths,
            settings=settings,
            embedding_settings=embedding_settings,
            budget=budget,
        )
    if execution_mode is BenchmarkExecutionMode.HEADED:
        from .headed import HeadedBenchmarkCell

        return HeadedBenchmarkCell(
            paths=paths,
            settings=settings,
            embedding_settings=embedding_settings,
            metered_llm=_MeteredLLMService(
                FrozenLLMSettingsSource(settings),
                budget,
            ),
        )
    raise BenchmarkInputError("unsupported_execution_mode")


def collect_metrics(
    *,
    sampling_responses: list[dict[str, Any]],
    dataset_service: Any,
    snapshot: Any | None,
) -> BenchmarkMetrics:
    messages = list(getattr(snapshot, "messages", [])) if snapshot is not None else []
    message_counts: dict[str, int] = {}
    tool_call_counts: dict[str, int] = {}
    tool_result_counts: dict[str, int] = {}
    for message in messages:
        kind = enum_value(getattr(message, "kind", None))
        message_counts[kind] = message_counts.get(kind, 0) + 1
        if kind == "tool_call":
            name = str(getattr(message, "tool_id", "") or "unknown")
            tool_call_counts[name] = tool_call_counts.get(name, 0) + 1
        if kind == "tool_result":
            status = enum_value(getattr(message, "result_status", None)) or "unknown"
            tool_result_counts[status] = tool_result_counts.get(status, 0) + 1
    usage_count, token_usage = _provider_usage_metrics(sampling_responses)
    return BenchmarkMetrics(
        usage_reported_primary_response_count=usage_count,
        token_usage=token_usage,
        message_counts=message_counts,
        tool_call_counts_by_name=tool_call_counts,
        tool_result_counts_by_status=tool_result_counts,
        derived_dataset_count=len(dataset_service.list_generated_datasets()),
    )


def incremental_metrics(current: BenchmarkMetrics, previous: BenchmarkMetrics, seconds: float) -> BenchmarkMetrics:
    """Snapshots contain the whole conversation; report each request's delta once."""
    def counts(field: str) -> dict[str, int]:
        before = getattr(previous, field)
        return {key: value - before.get(key, 0) for key, value in getattr(current, field).items() if value != before.get(key, 0)}

    usage = current.token_usage
    if usage is not None and previous.token_usage is not None:
        usage = TokenUsage(**{
            key: value - getattr(previous.token_usage, key)
            for key, value in usage.to_payload().items()
        })
    response_count = current.usage_reported_primary_response_count
    if response_count is not None:
        response_count -= previous.usage_reported_primary_response_count or 0
    return BenchmarkMetrics(
        turn_seconds=seconds,
        sampling_round_count=current.sampling_round_count - previous.sampling_round_count,
        usage_reported_primary_response_count=response_count,
        token_usage=usage,
        message_counts=counts("message_counts"),
        tool_call_counts_by_name=counts("tool_call_counts_by_name"),
        tool_result_counts_by_status=counts("tool_result_counts_by_status"),
        provider_retry_count=current.provider_retry_count - previous.provider_retry_count,
        derived_dataset_count=current.derived_dataset_count - previous.derived_dataset_count,
    )


def _provider_usage_metrics(responses: list[dict[str, Any]]) -> tuple[int, TokenUsage | None]:
    """Count actual provider responses even if a user turn never reaches completion."""
    usages = [response["usage"] for response in responses if response.get("usage") is not None]
    if len(usages) != len(responses):
        return len(usages), None
    return len(usages), TokenUsage(**{
        key: sum(usage[key] for usage in usages)
        for key in ("input_tokens", "cached_input_tokens", "output_tokens", "total_tokens")
    })


def benchmark_paths(home: Path) -> AppPaths:
    return ensure_app_dirs(
        AppPaths(
            home=home,
            config=home / "config",
            logs=home / "logs",
            cache=home / "cache",
            state=home / "state",
            temp=home / "temp",
            artifacts=home / "artifacts",
            resources=package_root() / "resources",
        )
    )


def enum_value(value: Any) -> str:
    return str(getattr(value, "value", value) or "")
