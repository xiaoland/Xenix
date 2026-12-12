"""Assemble shared runtime services while leaving transport and startup to the caller."""

from __future__ import annotations

from dataclasses import dataclass

from .application_lifetime import ApplicationLifetime
from .application_services import ApplicationServices
from .config import AppPaths
from .observability import LLMUsageObservability
from .services.agent.composition import build_headless_agent_services
from .services.ai_settings import AIConversationSettingsSource, AIEmbeddingSettingsSource, AISettingsService
from .services.embedding_service import EmbeddingService, EmbeddingSettingsSource
from .services.job_service import JobQueryService
from .services.knowledge_derivation_service import KnowledgeDerivationService
from .services.knowledge_document_lifecycle_service import KnowledgeDocumentLifecycleService
from .services.knowledge_import_service import KnowledgeImportService
from .services.knowledge_index_service import KnowledgeIndexService
from .services.knowledge_task_query import KnowledgeTaskQueryService
from .services.llm import LLMService, LLMSettingsSource
from .services.ml.worker_settings import MLWorkerSettingsService
from .services.paddle_ocr import PaddleOcrDeploymentService
from .services.storage.bootstrap import StorageContext
from .services.storage.repositories import KnowledgeRepository


@dataclass(frozen=True)
class RuntimeServices:
    application: ApplicationServices
    ai_settings: AISettingsService
    ml_worker_settings: MLWorkerSettingsService
    knowledge_documents: KnowledgeDocumentLifecycleService
    jobs: JobQueryService


def build_runtime_services(
    *,
    paths: AppPaths,
    context: StorageContext,
    lifetime: ApplicationLifetime,
    usage_observability: LLMUsageObservability,
    conversation_settings: LLMSettingsSource | None = None,
    llm_service: LLMService | None = None,
    embedding_service: EmbeddingService | None = None,
    worker_settings: MLWorkerSettingsService | None = None,
    embedding_settings: EmbeddingSettingsSource | None = None,
    automatic_ocr: PaddleOcrDeploymentService | None = None,
) -> RuntimeServices:
    """Register every domain handler before the caller starts recovery and dispatch."""
    ml_worker_settings_service = worker_settings or MLWorkerSettingsService(paths)
    ai_settings_service = AISettingsService(paths)
    embedding_settings_service = embedding_settings or AIEmbeddingSettingsSource(ai_settings_service)
    llm_service = llm_service or LLMService(conversation_settings or AIConversationSettingsSource(ai_settings_service))
    agent_services = build_headless_agent_services(
        paths=paths,
        session_factory=context.session_factory,
        llm=llm_service,
        embedding_service=embedding_service,
        embedding_settings_service=embedding_settings_service,
        ml_worker_settings=ml_worker_settings_service,
        start_scheduler=False,
        usage_observability=usage_observability,
    )
    scheduler = agent_services.scheduler
    knowledge_index_service = KnowledgeIndexService(
        session_factory=context.session_factory,
        semantic_service=agent_services.knowledge_semantic,
        embedding_service=agent_services.embedding,
        embedding_settings_source=embedding_settings_service,
        scheduler=scheduler,
    )
    lifetime.add_cleanup("knowledge_index_service", knowledge_index_service.shutdown)
    knowledge_derivation_service = KnowledgeDerivationService(
        paths=paths,
        session_factory=context.session_factory,
        retrieval_ready_notifier=knowledge_index_service.notify_corpus_changed,
        scheduler=scheduler,
    )
    lifetime.add_cleanup("knowledge_derivation_service", knowledge_derivation_service.shutdown)
    knowledge_import_service = KnowledgeImportService(
        paths=paths,
        session_factory=context.session_factory,
        artifact_service=agent_services.artifacts,
        knowledge_repository=KnowledgeRepository(),
        canonical_ready_notifier=knowledge_derivation_service.enqueue_generation,
        corpus_changed_notifier=knowledge_index_service.notify_corpus_changed,
        scheduler=scheduler,
        automatic_ocr=automatic_ocr,
    )
    lifetime.add_cleanup("knowledge_import_service", knowledge_import_service.shutdown)
    knowledge_document_lifecycle_service = KnowledgeDocumentLifecycleService(
        session_factory=context.session_factory,
        index_service=knowledge_index_service,
    )
    knowledge_task_query_service = KnowledgeTaskQueryService(context.session_factory)
    job_query_service = JobQueryService(
        context.session_factory,
        knowledge_task_query_service,
    )
    from .services.knowledge_job_handlers import (
        KnowledgeDerivationHandler,
        KnowledgeImportHandler,
        KnowledgeIndexHandler,
    )

    knowledge_handlers = [
        KnowledgeImportHandler(knowledge_import_service),
        KnowledgeDerivationHandler(knowledge_derivation_service),
        KnowledgeIndexHandler(knowledge_index_service),
    ]
    for handler in knowledge_handlers:
        scheduler.register_handler(handler)
    lifetime.add_cleanup("job scheduler", scheduler.shutdown)

    return RuntimeServices(
        application=ApplicationServices(
            agent=agent_services,
            knowledge_import=knowledge_import_service,
            knowledge_derivation=knowledge_derivation_service,
            knowledge_index=knowledge_index_service,
            knowledge_tasks=knowledge_task_query_service,
        ),
        ai_settings=ai_settings_service,
        ml_worker_settings=ml_worker_settings_service,
        knowledge_documents=knowledge_document_lifecycle_service,
        jobs=job_query_service,
    )
