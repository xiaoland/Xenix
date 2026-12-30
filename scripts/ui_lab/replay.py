"""Replay selected development conversation excerpts through the desktop presentation layer."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit

import pandas as pd

from xenix.config import ensure_app_dirs, get_app_paths
from xenix.services.agent.chatbot_events import ChatbotEvent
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
)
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
        for name in ("segments", "churn"):
            data = json.loads((INPUTS / f"{name}.json").read_text(encoding="utf-8"))
            tid = data["thread"]
            events = []
            for index, row in enumerate(data["events"]):
                if text := row.get("text"):
                    row["content_blocks"] = [{"type": "text", "text": text}]
                events.append(
                    ChatbotEvent(id=f"{tid}-{index}", sequence_index=index, source_message_ids=[index + 1], **row)
                )
            self.add_thread(tid, data["title"], events)
            for chart in data.get("charts", []):
                key = chart["key"]
                source = AuditInput.model_validate(chart["source"])
                graph = graph_vegalite_dataset(
                    paths, user_spec=chart["spec"], frame=pd.DataFrame(chart["rows"]), dataset_name=source.title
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
        option = SimpleNamespace(label=model_label, fq_model_key=model_label)
        models = SimpleNamespace(model_options=lambda: [option], default_fq_model_key=lambda: option.fq_model_key)
        artifacts = SimpleNamespace(resolve_uri=self.resolve_uri)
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
                    Mock(list_workspace_datasets=Mock(return_value=[])),
                    lambda parent: JobCenterView(Mock(list_jobs=Mock(return_value=[])), parent=parent),
                    owner,
                ),
                auxiliary=lambda owner: AuxiliaryWindowCoordinator(
                    owner, settings_factory=Mock(), knowledge_factory=None
                ),
            ),
            conversation_executor=Mock(),
        )
