"""Assemble shared runtime services while leaving transport and startup to the caller."""

from __future__ import annotations

from dataclasses import dataclass

from .application_lifetime import ApplicationLifetime
from .application_services import ApplicationServices, RuntimeServices, Workspace
from .config import AppPaths
from .observability import LLMUsageObservability
from .services.agent.composition import build_headless_agent_services
from .services.ai_settings import AIConversationSettingsSource, AIEmbeddingSettingsSource, AISettingsService
from .services.audit_service import AuditQueryService
from .services.embedding_service import EmbeddingService, EmbeddingSettingsSource
from .services.job_service import JobQueryService
from .services.knowledge_derivation_service import KnowledgeDerivationService
from .services.knowledge_document_lifecycle_service import KnowledgeDocumentLifecycleService
from .services.knowledge_import_service import ImportExecution, KnowledgeImportService
from .services.knowledge_index_service import KnowledgeIndexService
from .services.knowledge_task_query import KnowledgeTaskQueryService
from .services.llm import LLMService
from .services.ml.worker_settings import MLWorkerSettingsService
from .services.paddle_ocr import PaddleOcrDeploymentService
from .services.project_workspace import ProjectWorkspaceService
from .services.storage.bootstrap import StorageContext
from .services.storage.repositories import KnowledgeRepository


@dataclass(frozen=True, kw_only=True)
class ManagedRuntime:
    """托管版成组接入账户模型、向量配置、本地计算和自动 OCR。"""

    llm: LLMService
    embedding: EmbeddingService
    embedding_settings: EmbeddingSettingsSource
    workers: MLWorkerSettingsService
    automatic_ocr: PaddleOcrDeploymentService


def build_runtime_services(
    *,
    paths: AppPaths,
    context: StorageContext,
    lifetime: ApplicationLifetime,
    usage_observability: LLMUsageObservability,
    managed: ManagedRuntime | None = None,
) -> RuntimeServices:
    """Register every domain handler before the caller starts recovery and dispatch."""
    ai_settings = AISettingsService(paths)
    if managed is None:
        workers = MLWorkerSettingsService(paths)
        embedding_settings: EmbeddingSettingsSource = AIEmbeddingSettingsSource(ai_settings)
        llm = LLMService(AIConversationSettingsSource(ai_settings))
    else:
        workers = managed.workers
        embedding_settings = managed.embedding_settings
        llm = managed.llm

    agent = build_headless_agent_services(
        paths=paths,
        session_factory=context.session_factory,
        llm=llm,
        embedding_service=managed.embedding if managed else None,
        embedding_settings_service=embedding_settings,
        ml_worker_settings=workers,
        start_scheduler=False,
        usage_observability=usage_observability,
    )
    scheduler = agent.scheduler
    index = KnowledgeIndexService(
        session_factory=context.session_factory,
        semantic_service=agent.knowledge_semantic,
        embedding_service=agent.embedding,
        embedding_settings_source=embedding_settings,
        scheduler=scheduler,
    )
    lifetime.add_cleanup("knowledge_index_service", index.shutdown)
    derivation = KnowledgeDerivationService(
        paths=paths,
        session_factory=context.session_factory,
        retrieval_ready_notifier=index.notify_corpus_changed,
        scheduler=scheduler,
    )
    lifetime.add_cleanup("knowledge_derivation_service", derivation.shutdown)
    imports = KnowledgeImportService(
        paths=paths,
        session_factory=context.session_factory,
        artifact_service=agent.artifacts,
        knowledge_repository=KnowledgeRepository(),
        canonical_ready_notifier=derivation.enqueue_generation,
        corpus_changed_notifier=index.notify_corpus_changed,
        execution=ImportExecution(
            scheduler=scheduler,
            automatic_ocr=managed.automatic_ocr if managed else None,
        ),
    )
    lifetime.add_cleanup("knowledge_import_service", imports.shutdown)
    documents = KnowledgeDocumentLifecycleService(
        session_factory=context.session_factory,
        index_service=index,
    )
    tasks = KnowledgeTaskQueryService(context.session_factory)
    jobs = JobQueryService(context.session_factory, tasks)
    from .services.knowledge_job_handlers import (
        KnowledgeDerivationHandler,
        KnowledgeImportHandler,
        KnowledgeIndexHandler,
    )

    knowledge_handlers = [
        KnowledgeImportHandler(imports),
        KnowledgeDerivationHandler(derivation),
        KnowledgeIndexHandler(index),
    ]
    for handler in knowledge_handlers:
        scheduler.register_handler(handler)
    lifetime.add_cleanup("job scheduler", scheduler.shutdown)

    return RuntimeServices(
        workspace=Workspace(
            projects=ProjectWorkspaceService(context.session_factory),
            conversations=agent.harness,
            datasets=agent.datasets,
            artifacts=agent.artifacts,
            audit=AuditQueryService(context.session_factory),
            jobs=jobs,
        ),
        application=ApplicationServices(
            agent=agent,
            knowledge_import=imports,
            knowledge_derivation=derivation,
            knowledge_index=index,
            knowledge_tasks=tasks,
        ),
        ai_settings=ai_settings,
        ml_worker_settings=workers,
        knowledge_documents=documents,
    )
