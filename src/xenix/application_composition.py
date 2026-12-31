"""Desktop composition root: construct services and inject feature-specific UI ports.

Import this module after the splash is visible. It owns wiring, while app.py owns
startup/recovery and ApplicationLifetime owns release. Widgets never receive the
composition root or an unrestricted service bag.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtWidgets import QWidget

from .application_lifetime import ApplicationLifetime
from .application_services import ApplicationServices, RuntimeServices
from .config import AppPaths
from .edition import AUTOMATIC_TITLES_OFF_FILE
from .i18n import TranslationManager
from .observability import LLM_USAGE_JOURNAL_FILE_NAME, LocalLLMUsageObservability
from .runtime_composition import ManagedRuntime, build_runtime_services
from .services.knowledge_workspace_service import KnowledgeTaskActions, KnowledgeWorkspaceService
from .services.link_router import LinkRouter
from .services.paddle_ocr import PaddleOcrDeploymentService
from .services.storage.layout import database_path
from .services.transcription import VOCABULARY_FILE
from .ui.chat_workspace import ConversationServices
from .ui.conversation_voice import VoiceServices
from .ui.main_window import MainWindow, WorkbenchAccount, WorkbenchWindows
from .ui.workbench_inspector import WorkbenchInspector
from .ui.settings import SettingsEnvironment

if TYPE_CHECKING:
    from .consumer_study import ResponseStudy
    from .consumer import ConsumerSession
    from .services.storage.bootstrap import StorageContext

_HINT_DATASETS = 40
_HINT_COLUMN_DATASETS = 3


def _desktop_ocr(paths: AppPaths, *, automatic: bool) -> PaddleOcrDeploymentService | None:
    # The native runtime catalog ships a Windows executable.
    if sys.platform == "darwin":
        return None
    return PaddleOcrDeploymentService(paths, automatic=automatic)


def build_workbench_window(
    *,
    paths: AppPaths,
    context: StorageContext,
    translation_manager: TranslationManager,
    log_path: Path,
    lifetime: ApplicationLifetime,
    on_services_ready: Callable[[ApplicationServices], None] | None = None,
    consumer_session: ConsumerSession | None = None,
) -> MainWindow:
    """Assemble all handlers before recovery or dispatch starts."""
    paddle_ocr_deployment = _desktop_ocr(paths, automatic=consumer_session is not None)
    managed, account = (
        _managed_workbench(paths, lifetime, consumer_session, paddle_ocr_deployment)
        if consumer_session is not None else (None, None)
    )
    runtime = build_runtime_services(
        paths=paths,
        context=context,
        lifetime=lifetime,
        usage_observability=LocalLLMUsageObservability(paths.logs / LLM_USAGE_JOURNAL_FILE_NAME),
        managed=managed,
    )
    workspace = runtime.workspace
    application = runtime.application
    agent_services = application.agent
    from .ui.conversation.shortcuts import SHORTCUT_SETTINGS_FILE
    from .ui.history import HarnessHistoryAdapter

    voice = _voice_services(paths, runtime, consumer_session)
    windows = _feature_windows(
        runtime, SettingsEnvironment(paths, log_path, database_path(paths), translation_manager),
        paddle_ocr_deployment, managed_models=managed is not None, study=account.study if account else None,
    )
    window = MainWindow(
        conversation=ConversationServices(
            current_locale=translation_manager.current_locale,
            session=workspace.conversations,
            models=agent_services.llm,
            artifacts=workspace.artifacts,
            link_router=LinkRouter(artifact_service=agent_services.artifacts),
        ),
        shortcut_settings_path=paths.config / SHORTCUT_SETTINGS_FILE,
        history_port=HarnessHistoryAdapter(agent_services.harness),
        project_workspace=workspace.projects,
        windows=windows,
        account=account,
        voice=voice,
    )
    lifetime.add_cleanup("main window", window.close)
    if consumer_session is not None:
        consumer_session.signed_out.connect(window.pause_hosted_chats)
        consumer_session.changed.connect(window.refresh_hosted_models)
        consumer_session.restore()
    runtime.start()
    if on_services_ready is not None:
        on_services_ready(application)

    return window


def _voice_services(
    paths: AppPaths, runtime: RuntimeServices, consumer_session: ConsumerSession | None,
) -> VoiceServices:
    from .ui.voice.microphones import MICROPHONE_FILE
    from .ui.voice.transcribers import ProviderTranscriber, Transcriber

    transcriber: Transcriber
    if consumer_session is not None:
        from .consumer_transcription import ConsumerTranscriber

        transcriber = ConsumerTranscriber(consumer_session)
    else:
        transcriber = ProviderTranscriber(lambda: runtime.ai_settings.load().transcription_settings())
    workspace = runtime.workspace

    def hints(thread_id: int | None, project_id: int | None) -> list[str]:
        """Project and data names, then the columns of the few datasets people are most likely discussing."""
        datasets = workspace.datasets.list_workspace_datasets(project_id, thread_id=thread_id)
        names = [project.name for project in workspace.projects.list_projects() if project.id == project_id]
        names += [dataset.name for dataset in datasets[:_HINT_DATASETS]]
        for dataset in datasets[:_HINT_COLUMN_DATASETS]:
            names += workspace.datasets.preview_dataset(dataset.id).columns
        return names

    return VoiceServices(transcriber, paths.config / VOCABULARY_FILE, paths.config / MICROPHONE_FILE, hints)


def _managed_workbench(
    paths: AppPaths, lifetime: ApplicationLifetime, consumer_session: ConsumerSession,
    paddle_ocr_deployment: PaddleOcrDeploymentService | None,
) -> tuple[ManagedRuntime, WorkbenchAccount]:
    from .consumer_gateway import (
        ConsumerEmbeddingService,
        ConsumerEmbeddingSettings,
        ConsumerLLMService,
        LocalWorkers,
    )
    from .ui.consumer_account import ConsumerAccountButton, ConsumerAccountDialog, require_chat

    lifetime.add_cleanup("consumer account", consumer_session.shutdown)
    embedding_settings = ConsumerEmbeddingSettings(consumer_session)
    managed = ManagedRuntime(
        llm=ConsumerLLMService(consumer_session, paths.config / AUTOMATIC_TITLES_OFF_FILE),
        embedding=ConsumerEmbeddingService(embedding_settings),
        embedding_settings=embedding_settings,
        workers=LocalWorkers(paths),
        automatic_ocr=paddle_ocr_deployment,
    )

    def show_account(owner: QWidget) -> None:
        dialog = ConsumerAccountDialog(consumer_session, owner)
        dialog.exec()
        dialog.deleteLater()

    from .consumer_study import ResponseStudy
    from .ui.consumer_auth import confirm_sharing

    study = consumer_session.study = ResponseStudy(consumer_session, paths.config)

    def admit(owner: QWidget) -> bool:
        if not require_chat(consumer_session, owner):
            return False
        if study.choice is None:
            confirm_sharing(owner, study)
        return True

    button = ConsumerAccountButton(consumer_session, show_account)
    return managed, WorkbenchAccount(
        button, admit, study=study, turn_finished=button.refresh_balance,
        usage_tooltip=button.show_conversation_usage,
    )


def _feature_windows(
    runtime: RuntimeServices, environment: SettingsEnvironment,
    paddle_ocr_deployment: PaddleOcrDeploymentService | None, *, managed_models: bool, study: ResponseStudy | None,
) -> WorkbenchWindows:
    workspace = runtime.workspace
    application = runtime.application
    agent_services = application.agent
    from .runtime_profile import is_isolated_home_path
    from .ui.macos_update import MacUpdateController, bundled_updater

    bridge = None if is_isolated_home_path(environment.paths.home) or "--smoke-test" in sys.argv else bundled_updater()
    knowledge_workspace_service = KnowledgeWorkspaceService(
        knowledge_service=agent_services.knowledge,
        task_query=application.knowledge_tasks,
        index_service=application.knowledge_index,
        ocr_deployment=paddle_ocr_deployment,
    )

    from .ui.job_center import JobCenterView
    from .ui.knowledge_workspace import KnowledgeWorkspaceDialog
    from .ui.settings import SettingsCapabilities, SettingsDialog
    from .ui.software_update import SoftwareUpdateController
    from .ui.windows.auxiliary import AuxiliaryWindowCoordinator

    def create_settings(owner: QWidget) -> SettingsDialog:
        return SettingsDialog(
            environment=environment,
            ai_settings_service=runtime.ai_settings,
            ml_worker_settings_service=runtime.ml_worker_settings,
            capabilities=SettingsCapabilities(
                managed_models=managed_models, study=study,
                ocr_deployment=paddle_ocr_deployment,
                knowledge_index=application.knowledge_index,
            ),
            parent=owner,
        )

    def create_knowledge(owner: QWidget, open_settings: Callable[[], None]) -> KnowledgeWorkspaceDialog:
        return KnowledgeWorkspaceDialog(
            actions=KnowledgeTaskActions(
                application.knowledge_import,
                application.knowledge_derivation,
                application.knowledge_index,
            ),
            task_query_service=application.knowledge_tasks,
            workspace_service=knowledge_workspace_service,
            document_lifecycle_service=runtime.knowledge_documents,
            open_knowledge_settings=open_settings,
            parent=owner,
        )

    def create_job_center(owner: QWidget) -> JobCenterView:
        return JobCenterView(
            workspace.jobs,
            scheduler=agent_services.scheduler,
            ml_service=agent_services.ml,
            audit=workspace.audit,
            parent=owner,
        )

    def create_auxiliary(owner: QWidget) -> AuxiliaryWindowCoordinator:
        controller: MacUpdateController | SoftwareUpdateController | None = None
        if bridge is not None:
            controller = MacUpdateController(owner, bridge)
        elif sys.platform == "win32":
            from .services.update_service import UpdateService

            controller = SoftwareUpdateController(owner, UpdateService(environment.paths, environment.db_path))
        return AuxiliaryWindowCoordinator(
            owner,
            settings_factory=create_settings,
            knowledge_factory=create_knowledge,
            update_controller=controller,
        )

    return WorkbenchWindows(
        auxiliary=create_auxiliary,
        inspector=lambda owner: WorkbenchInspector(
            workspace.audit, workspace.artifacts, workspace.datasets, create_job_center, owner,
        ),
    )
