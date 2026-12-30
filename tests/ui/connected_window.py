"""Desktop test composition with real services and per-window failure evidence."""

from __future__ import annotations

import io
import json
from dataclasses import dataclass
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from tests.ui.pytest_plugin import UiArtifactRegistry
from xenix.services.agent import AgentHarnessService
from xenix.services.artifact_service import ArtifactService
from xenix.services.audit_service import AuditQueryService
from xenix.services.dataset_service import DatasetService
from xenix.services.job_service import JobQueryService
from xenix.services.link_router import LinkRouter
from xenix.services.llm import AgentToolRegistry, LLMConversationService, LLMProviderConfig, LLMService, LLMSettings
from xenix.services.project_workspace import ProjectWorkspaceService
from xenix.services.storage.bootstrap import StorageContext
from xenix.ui.chat_workspace import ConversationServices
from xenix.ui.history import HarnessHistoryAdapter
from xenix.ui.job_center import JobCenterView
from xenix.ui.main_window import MainWindow, WorkbenchWindows
from xenix.ui.windows.auxiliary import AuxiliaryWindowCoordinator
from xenix.ui.workbench_inspector import WorkbenchInspector


@dataclass
class ConnectedWindows:
    qtbot: QtBot
    ui_artifacts: UiArtifactRegistry
    storage: StorageContext
    tmp_path: Path

    def open(self, name: str, llm_service: LLMService) -> MainWindow:
        artifact_service = ArtifactService(self.storage.session_factory)
        conversation_service = LLMConversationService(
            session_factory=self.storage.session_factory,
            tool_registry=AgentToolRegistry(paged_results_dir=self.tmp_path / "pages"),
            llm_service=llm_service,
        )
        datasets = DatasetService(self.storage.session_factory, self.storage.paths)
        harness = AgentHarnessService(
            conversation_service=conversation_service,
            dataset_service=datasets,
            llm_service=llm_service,
        )
        window = MainWindow(
            conversation=ConversationServices(
                session=harness,
                models=llm_service,
                artifacts=artifact_service,
                link_router=LinkRouter(artifact_service=artifact_service),
                current_locale=lambda: "en_US",
            ),
            history_port=HarnessHistoryAdapter(harness),
            project_workspace=ProjectWorkspaceService(self.storage.session_factory),
            windows=WorkbenchWindows(
                inspector=lambda owner: WorkbenchInspector(
                    AuditQueryService(self.storage.session_factory),
                    artifact_service,
                    datasets,
                    lambda owner: JobCenterView(JobQueryService(self.storage.session_factory), parent=owner),
                    owner,
                ),
                auxiliary=lambda owner: AuxiliaryWindowCoordinator(
                    owner,
                    settings_factory=lambda _parent: pytest.fail("Unexpected settings window"),
                    knowledge_factory=None,
                ),
            ),
        )
        self.qtbot.addWidget(window)
        self.ui_artifacts.register(window, name=name)
        window.show()
        return window


def model_switch_settings() -> LLMSettings:
    return LLMSettings(
        providers=[
            LLMProviderConfig(
                key="alpha",
                display_name="Alpha",
                base_url="https://alpha.example.test",
                api_key="alpha-key",
                models=["default-model"],
                streaming_enabled=False,
            ),
            LLMProviderConfig(
                key="beta",
                display_name="Beta",
                base_url="https://beta.example.test",
                api_key="beta-key",
                models=["analyst-model"],
                streaming_enabled=False,
            ),
        ],
        default_fq_model_key="alpha/default-model",
    )


def completion(answer: str) -> io.BytesIO:
    return io.BytesIO(json.dumps({"choices": [{"message": {"role": "assistant", "content": answer}}]}).encode())
