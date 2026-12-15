"""Desktop composition root: construct services and inject feature-specific UI ports.

Import this module after the splash is visible. It owns wiring, while app.py owns
startup/recovery and ApplicationLifetime owns release. Widgets never receive the
composition root or an unrestricted service bag.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtWidgets import QWidget

from .application_lifetime import ApplicationLifetime
from .application_services import ApplicationServices
from .config import AppPaths
from .i18n import TranslationManager
from .observability import LLM_USAGE_JOURNAL_FILE_NAME, LocalLLMUsageObservability
from .runtime_composition import build_runtime_services
from .services.knowledge_workspace_service import KnowledgeWorkspaceService
from .services.link_router import LinkRouter
from .services.paddle_ocr import PaddleOcrDeploymentService
from .services.storage.layout import database_path
from .ui.main_window import MainWindow

if TYPE_CHECKING:
    from .consumer import ConsumerSession
    from .services.storage.bootstrap import StorageContext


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
    llm_service = None
    embedding_service = None
    workers = None
    admit_chat = None
    embedding_settings = None
    account_button = None
    if consumer_session is not None:
        from .consumer_gateway import ConsumerLLMService, ConsumerEmbeddingService, ConsumerEmbeddingSettings, LocalWorkers
        from .ui.consumer_account import ConsumerAccountButton, ConsumerAccountDialog

        lifetime.add_cleanup("consumer account", consumer_session.shutdown)
        llm_service = ConsumerLLMService(consumer_session)
        workers = LocalWorkers(paths)
        embedding_settings = ConsumerEmbeddingSettings(consumer_session)

        embedding_service = ConsumerEmbeddingService(embedding_settings)

        def show_account(owner: QWidget) -> None:
            dialog = ConsumerAccountDialog(consumer_session, owner)
            dialog.exec()
            dialog.deleteLater()

        def require_chat(owner: QWidget) -> bool:
            active = consumer_session.active
            if active is None or not active.account.chat:
                show_account(owner)
                return False
            return True

        account_button = ConsumerAccountButton(consumer_session, show_account)
        admit_chat = require_chat
    paddle_ocr_deployment = PaddleOcrDeploymentService(paths, automatic=consumer_session is not None)
    runtime = build_runtime_services(
        paths=paths,
        context=context,
        lifetime=lifetime,
        usage_observability=LocalLLMUsageObservability(paths.logs / LLM_USAGE_JOURNAL_FILE_NAME),
        llm_service=llm_service,
        embedding_service=embedding_service,
        worker_settings=workers,
        embedding_settings=embedding_settings,
        automatic_ocr=paddle_ocr_deployment if consumer_session is not None else None,
    )
    application = runtime.application
    agent_services = application.agent
    scheduler = agent_services.scheduler
    link_router = LinkRouter(artifact_service=agent_services.artifacts)
    from .services.update_service import UpdateService

    update_service = UpdateService(paths, database_path(paths))
    knowledge_workspace_service = KnowledgeWorkspaceService(
        knowledge_service=agent_services.knowledge,
        task_query=application.knowledge_tasks,
        index_service=application.knowledge_index,
        ocr_deployment=paddle_ocr_deployment,
    )

    from .ui.conversation.shortcuts import SHORTCUT_SETTINGS_FILE
    from .services.audit_service import AuditQueryService
    from .services.project_workspace import ProjectWorkspaceService
    from .ui.history import HarnessHistoryAdapter
    from .ui.job_center import JobCenterView
    from .ui.knowledge_workspace import KnowledgeWorkspaceDialog
    from .ui.settings import SettingsDialog
    from .ui.software_update import SoftwareUpdateController
    from .ui.windows.auxiliary import AuxiliaryWindowCoordinator

    def create_settings(owner: QWidget) -> SettingsDialog:
        return SettingsDialog(
            paths=paths,
            log_path=log_path,
            db_path=database_path(paths),
            translation_manager=translation_manager,
            ai_settings_service=runtime.ai_settings,
            ml_worker_settings_service=runtime.ml_worker_settings,
            update_service=update_service,
            paddle_ocr_deployment=paddle_ocr_deployment,
            knowledge_index_service=application.knowledge_index,
            parent=owner,
            managed_models=consumer_session is not None,
        )

    def create_knowledge(owner: QWidget, open_settings: Callable[[], None]) -> KnowledgeWorkspaceDialog:
        return KnowledgeWorkspaceDialog(
            import_service=application.knowledge_import,
            derivation_service=application.knowledge_derivation,
            knowledge_service=agent_services.knowledge,
            knowledge_index_service=application.knowledge_index,
            ocr_deployment=paddle_ocr_deployment,
            task_query_service=application.knowledge_tasks,
            workspace_service=knowledge_workspace_service,
            document_lifecycle_service=runtime.knowledge_documents,
            open_knowledge_settings=open_settings,
            parent=owner,
        )

    audit = AuditQueryService(context.session_factory)

    def create_job_center(owner: QWidget) -> JobCenterView:
        return JobCenterView(
            runtime.jobs,
            scheduler=scheduler,
            ml_service=agent_services.ml,
            audit=audit,
            parent=owner,
        )

    def create_auxiliary(owner: QWidget) -> AuxiliaryWindowCoordinator:
        return AuxiliaryWindowCoordinator(
            owner,
            settings_factory=create_settings,
            knowledge_factory=create_knowledge,
            update_controller=(SoftwareUpdateController(owner, update_service) if update_service is not None else None),
        )

    window = MainWindow(
        current_locale=translation_manager.current_locale,
        agent_harness_service=agent_services.harness,
        shortcut_settings_path=paths.config / SHORTCUT_SETTINGS_FILE,
        llm_service=agent_services.llm,
        artifact_service=agent_services.artifacts,
        link_router=link_router,
        history_port=HarnessHistoryAdapter(agent_services.harness),
        project_workspace=ProjectWorkspaceService(context.session_factory),
        audit=audit,
        datasets=agent_services.datasets,
        jobs_factory=create_job_center,
        auxiliary_factory=create_auxiliary,
        account_button=account_button,
        admit_chat=admit_chat,
    )
    lifetime.add_cleanup("main window", window.close)
    if consumer_session is not None:
        consumer_session.signed_out.connect(window.pause_hosted_chats)
        consumer_session.restore()
    scheduler.start()
    if on_services_ready is not None:
        on_services_ready(application)

    return window
