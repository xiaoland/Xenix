"""Headless composition root for the Agent service graph.

The caller owns runtime paths, storage, model configuration, observability,
and shutdown.  This module only joins the domain services at the Agent
boundary, so it is safe for both the desktop startup path and a headless
benchmark process.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.orm import sessionmaker
    from sqlmodel import Session

    from ...config import AppPaths
    from ...observability import LLMUsageObservability
    from ..artifact_service import ArtifactService
    from ..data_cleaning import DataCleaningService
    from ..data_transform import DataQueryTransformService
    from ..dataset_service import DatasetService
    from ..embedding_service import EmbeddingService, EmbeddingSettingsSource
    from ..job_scheduler import JobScheduler
    from ..knowledge_semantic_service import KnowledgeSemanticService
    from ..knowledge_service import KnowledgeService
    from ..llm import ConversationSnapshot, LLMService, ProviderMessage
    from ..llm.tool_registry import AgentToolRegistry
    from ..ml.worker_settings import MLWorkerSettingsService
    from ..ml_service import MLService
    from ..ml_task_service import MLTaskService
    from .harness_service import AgentHarnessService
    from .skill_catalog import AgentSkillCatalog
    from .tool_catalog import AgentToolCatalog
    from .tools import ToolServices


@dataclass(frozen=True)
class HeadlessAgentServices:
    """Public handles for the headless Agent graph.

    Conversation, concrete Tool, preprocessing, and Skill catalog instances
    remain graph details.  Their owners are exposed through the Harness and
    domain-facing service handles instead of adding a second authority.
    """

    harness: AgentHarnessService
    datasets: DatasetService
    artifacts: ArtifactService
    ml: MLService
    llm: LLMService
    knowledge: KnowledgeService
    embedding_settings: EmbeddingSettingsSource
    embedding: EmbeddingService
    knowledge_semantic: KnowledgeSemanticService
    scheduler: JobScheduler


def build_headless_agent_services(
    *,
    paths: AppPaths,
    session_factory: sessionmaker[Session],
    llm: LLMService,
    embedding_settings_service: EmbeddingSettingsSource,
    ml_worker_settings: MLWorkerSettingsService,
    usage_observability: LLMUsageObservability,
    embedding_service: EmbeddingService | None = None,
) -> HeadlessAgentServices:
    """Build the production Agent graph without owning its runtime lifecycle.

    The caller starts the scheduler after installing all domain handlers
    and owns shutdown. Construction never dispatches a job.

    Domain service factories retain desktop lazy construction while Tool
    registrations are assembled immediately. The supplied ``llm`` is the only
    provider gateway: leaving Harness ``provider`` as ``None`` preserves its
    Conversation -> ``LLMService.stream`` path.
    """

    from ..embedding_service import OpenAICompatibleEmbeddingService
    from ..knowledge_semantic_service import KnowledgeSemanticService
    from ..knowledge_service import KnowledgeService
    from ..knowledge_vector_store import LanceKnowledgeVectorStore

    domains, scheduler = _workspace_services(paths, session_factory, ml_worker_settings)
    embedding = embedding_service or OpenAICompatibleEmbeddingService(embedding_settings_service)
    semantic_knowledge = KnowledgeSemanticService(
        session_factory,
        embedding_service=embedding,
        vector_store=LanceKnowledgeVectorStore(paths),
    )
    knowledge = KnowledgeService(
        session_factory,
        semantic_search=semantic_knowledge,
    )

    harness = _bind_conversation(domains, session_factory, knowledge, llm, usage_observability)
    return HeadlessAgentServices(
        harness=harness,
        datasets=domains.dataset_service,
        artifacts=domains.artifact_service,
        ml=domains.ml_service,
        llm=llm,
        knowledge=knowledge,
        embedding_settings=embedding_settings_service,
        embedding=embedding,
        knowledge_semantic=semantic_knowledge,
        scheduler=scheduler,
    )


def _workspace_services(
    paths: AppPaths, session_factory: sessionmaker[Session], ml_worker_settings: MLWorkerSettingsService
) -> tuple[ToolServices, JobScheduler]:
    """Share lazy domain instances between the tools and the scheduler."""
    from ..artifact_service import ArtifactService
    from ..lazy_services import lazy_service
    from .tools import ToolServices

    def create_datasets() -> DatasetService:
        from ..dataset_service import DatasetService

        return DatasetService(session_factory, paths)

    def create_cleaning() -> DataCleaningService:
        from ..data_cleaning import DataCleaningService

        return DataCleaningService(paths)

    def create_transforms() -> DataQueryTransformService:
        from ..data_transform import DataQueryTransformService

        return DataQueryTransformService(paths)

    def create_ml_tasks() -> MLTaskService:
        from ..ml_task_service import MLTaskService

        return MLTaskService(session_factory, paths, worker_settings_service=ml_worker_settings)

    datasets = lazy_service(create_datasets)
    data_cleaning_service = lazy_service(create_cleaning)
    data_transform_service = lazy_service(create_transforms)
    ml_task_service = lazy_service(create_ml_tasks)
    from ..job_scheduler import JobScheduler
    from ..ml_job_handler import MLJobHandler

    scheduler = JobScheduler(session_factory, [MLJobHandler(ml_task_service)])

    def create_ml() -> MLService:
        from ..ml_service import MLService

        return MLService(
            paths=paths,
            session_factory=session_factory,
            dataset_service=datasets,
            ml_task_service=ml_task_service,
            scheduler=scheduler,
        )

    ml = lazy_service(create_ml)
    artifacts = ArtifactService(session_factory)
    domains = ToolServices(
        paths=paths,
        dataset_service=datasets,
        data_cleaning_service=data_cleaning_service,
        data_transform_service=data_transform_service,
        ml_service=ml,
        artifact_service=artifacts,
    )
    return domains, scheduler


def _bind_conversation(
    domains: ToolServices,
    session_factory: sessionmaker[Session],
    knowledge: KnowledgeService,
    llm: LLMService,
    usage_observability: LLMUsageObservability,
) -> AgentHarnessService:
    """Freeze tool visibility, then recover the canonical frontier before accepting turns."""
    from ..llm import AgentToolRegistry as LLMToolRegistry
    from ..llm import LLMConversationService
    from .harness_service import AgentHarnessService
    from .knowledge_tool import register_knowledge_lookup_tool
    from .skill_catalog import AgentSkillCatalog
    from .tool_catalog import AgentToolCatalog
    from .tools import build_agent_tools

    domain_tools = build_agent_tools(domains)
    llm_tools = LLMToolRegistry(
        domain_tools,
        paged_results_dir=domains.paths.state / "paged_results",
    )
    register_knowledge_lookup_tool(llm_tools, knowledge)
    from .audit_tools import register_audit_tools

    register_audit_tools(llm_tools, session_factory)
    llm_tools.collect_garbage(max_age_seconds=7 * 24 * 60 * 60)

    skill_catalog = AgentSkillCatalog.from_default_catalog()
    register_agent_skill_tools(llm_tools, skill_catalog)
    tool_catalog = AgentToolCatalog(llm_tools.list_specs())
    llm_tools.register(tool_catalog.activation_tool())
    conversation = LLMConversationService(
        session_factory=session_factory,
        llm_service=llm,
        tool_registry=llm_tools,
        context_messages_provider=lambda snapshot: agent_context_messages(skill_catalog, tool_catalog, snapshot),
        usage_observability=usage_observability,
    )
    conversation.discard_stale_pending_messages()

    return AgentHarnessService(
        conversation_service=conversation,
        provider=None,
        llm_service=llm,
        dataset_service=domains.dataset_service,
        tool_name_scope_provider=tool_catalog.scope_names,
    )


def register_agent_skill_tools(registry: AgentToolRegistry, catalog: AgentSkillCatalog) -> None:
    """Register guidance and resource readers without consulting conversation history."""
    activation = catalog.activation_tool()
    if activation is not None:
        registry.register(activation)
    for tool in catalog.resource_tools():
        registry.register(tool)


def agent_skill_activated_skill_names(snapshot: ConversationSnapshot) -> set[str]:
    from .skill_catalog import AGENT_SKILL_ACTIVATE_TOOL_NAME

    return {
        name.strip()
        for call in snapshot.successful_tool_arguments(AGENT_SKILL_ACTIVATE_TOOL_NAME)
        if isinstance(name := call.get("name"), str)
    }


def agent_context_messages(
    skills: AgentSkillCatalog,
    tools: AgentToolCatalog,
    snapshot: ConversationSnapshot,
) -> list[ProviderMessage]:
    """分别从已提交的调用恢复已读指南和可见工具，顺序与首次请求一致。"""
    guidance = skills.catalog_provider_message(activated_skill_names=agent_skill_activated_skill_names(snapshot))
    directory = tools.provider_message(snapshot)
    return [message for message in (guidance, directory) if message is not None]
