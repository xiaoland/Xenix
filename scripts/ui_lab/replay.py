"""Replay selected development conversation excerpts through the desktop presentation layer."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit

import pandas as pd
import polars as pl
from pydantic import TypeAdapter

from xenix.config import ensure_app_dirs, get_app_paths
from xenix.services.agent.chatbot_events import ChatbotEvent
from xenix.services.ai_providers import AIModelOption, fq_model_key
from xenix.services.analysis_graph.contracts import WordCloudSpec
from xenix.services.analysis_graph.wordcloud import graph_wordcloud_dataset
from xenix.services.analysis_graph.vegalite import graph_vegalite_dataset
from xenix.services.artifact_service import ResolvedArtifact
from xenix.services.audit_contracts import (
    AuditDetail,
    AuditFile,
    AuditInput,
    AuditReference,
    AuditSummary,
    AuditScope,
    OutputFilter,
    ThreadScope,
)
from xenix.services.dataset_contracts import RegisteredDatasetSummary
from xenix.services.job_service import JobItem
from xenix.services.storage.models import ArtifactKind
from xenix.ui.chat_workspace import ConversationServices
from xenix.ui.history import HarnessHistoryAdapter
from xenix.ui.job_center import JobCenterView
from xenix.ui.main_window import MainWindow, WorkbenchWindows
from xenix.ui.windows.auxiliary import AuxiliaryWindowCoordinator
from xenix.ui.workbench_inspector import WorkbenchInspector

INPUTS = Path(__file__).with_name("sessions")


class Replay:
    def __init__(self, home: Path):
        paths = ensure_app_dirs(get_app_paths(home=home))
        self.snapshots: dict[int, SimpleNamespace] = {}
        self.images: dict[int, ResolvedArtifact] = {}
        self.details: dict[str, AuditDetail] = {}
        self.datasets: dict[int, RegisteredDatasetSummary] = {}
        self.previews: dict[int, pl.DataFrame] = {}
        self.jobs: dict[int, list[JobItem]] = {}
        for name in ("segments", "dining", "reviews", "churn"):
            data = json.loads((INPUTS / f"{name}.json").read_text(encoding="utf-8"))
            tid = data["thread"]
            if dataset := data.get("dataset"):
                key = dataset["id"]
                self.datasets[tid] = RegisteredDatasetSummary(key, dataset["name"], None, None)
                self.previews[key] = pl.DataFrame(dataset["columns"])
            if "jobs" in data:
                self.jobs[tid] = TypeAdapter(list[JobItem]).validate_python(data["jobs"])
            events = []
            for index, row in enumerate(data["events"]):
                if text := row.get("text"):
                    row["content_blocks"] = [{"type": "text", "text": text}]
                row.setdefault("source_message_ids", [index + 1])
                events.append(ChatbotEvent(id=f"{tid}-{index}", sequence_index=index, **row))
            self.add_thread(tid, data["title"], events)
            for chart in data.get("charts", []):
                key = chart["key"]
                source = AuditInput.model_validate(chart["source"])
                frame = pd.DataFrame(chart["rows"])
                if chart.get("renderer") == "wordcloud":
                    graph = graph_wordcloud_dataset(
                        paths,
                        user_spec=WordCloudSpec.model_validate(chart["spec"]),
                        frame=frame,
                        dataset_name=source.title,
                    )
                else:
                    graph = graph_vegalite_dataset(
                        paths, user_spec=chart["spec"], frame=frame, dataset_name=source.title
                    )
                title = chart["spec"]["title"]
                self.images[key] = ResolvedArtifact(
                    artifact_id=key,
                    title=title,
                    kind=ArtifactKind.IMAGE,
                    absolute_path=graph.output_path,
                    exists=True,
                    ready_to_open=True,
                    mime_type="image/svg+xml",
                    preview_payload=dict(graph.graph_metadata),
                )
                ref = AuditReference(kind="artifact", id=key)
                summary = AuditSummary(
                    reference=ref,
                    title=title,
                    category="chart",
                    thread_id=tid,
                    created_at=chart["created_at"],
                    thread_title=data["title"],
                    thread_available=True,
                )
                self.details[ref.key] = AuditDetail(
                    summary=summary,
                    inputs=[source],
                    evidence={"analysis_graph": graph.graph_metadata},
                    files=[AuditFile(artifact_id=key, title=title, available=True)],
                )

    def add_thread(self, tid: int, title: str, events: list[ChatbotEvent]) -> None:
        thread = SimpleNamespace(
            id=tid,
            title=title,
            project_id=None,
            selected_fq_model_key=None,
            unread=False,
            last_turn_failed=False,
        )
        self.snapshots[tid] = SimpleNamespace(thread=thread, messages=[], events=events)

    def list_outputs(
        self, scope: AuditScope, *, filters: OutputFilter | None = None, limit: int = 50, offset: int = 0
    ) -> list[AuditSummary]:
        return [
            d.summary
            for d in self.details.values()
            if d.summary.thread_id == getattr(scope, "thread_id", None)
            and (filters is None or filters.matches(d.summary))
        ][offset : offset + limit]

    def get_detail(self, reference: AuditReference, *, thread_id: int | None = None) -> AuditDetail:
        return self.details[reference.key]

    def resolve_uri(self, uri: str) -> ResolvedArtifact:
        parts = urlsplit(uri)
        return self.images[int(parts.netloc or parts.path.lstrip("/"))]

    def window(self, *, model_label: str = "DeepSeek") -> MainWindow:
        session = Mock(
            list_threads=lambda: [s.thread for s in self.snapshots.values()],
            get_thread_snapshot=self.snapshots.__getitem__,
            project_chatbot_events=lambda snapshot: snapshot.events,
        )
        option = AIModelOption(
            provider_key="xenix-cloud", model_key=model_label,
            label=model_label, fq_model_key=fq_model_key("xenix-cloud", model_label),
        )
        models = SimpleNamespace(model_options=lambda: [option], default_fq_model_key=lambda: option.fq_model_key)
        artifacts = SimpleNamespace(resolve_uri=self.resolve_uri)
        datasets = Mock(
            list_workspace_datasets=lambda project_id, thread_id: (
                [self.datasets[thread_id]] if thread_id in self.datasets else []
            ),
            resolve_dataset_source_presentation=lambda key: None,
            preview_dataset=self.previews.__getitem__,
        )
        jobs = Mock(
            list_jobs=lambda scope, **_: self.jobs.get(scope.thread_id, []) if isinstance(scope, ThreadScope) else []
        )
        return MainWindow(
            conversation=ConversationServices(
                session=session, models=models, artifacts=artifacts, link_router=Mock(), current_locale=lambda: "zh_CN"
            ),
            history_port=HarnessHistoryAdapter(session),
            project_workspace=Mock(list_projects=lambda: []),
            windows=WorkbenchWindows(
                inspector=lambda owner: WorkbenchInspector(
                    self,
                    artifacts,
                    datasets,
                    lambda parent: JobCenterView(jobs, parent=parent),
                    owner,
                ),
                auxiliary=lambda owner: AuxiliaryWindowCoordinator(
                    owner, settings_factory=Mock(), knowledge_factory=None
                ),
            ),
            conversation_executor=Mock(),
        )
