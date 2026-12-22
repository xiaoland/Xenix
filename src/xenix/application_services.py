"""从这里阅读工作台的服务边界。

Workspace 是桌面和 HTTP 共用的业务入口。桌面装配把各功能用到的接口分别传给窗口。
RuntimeServices 还持有配置、知识流水线和启动权。ApplicationLifetime 按逆序释放它们。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .services.agent.composition import HeadlessAgentServices
    from .services.agent.contracts import WorkspaceConversations
    from .services.ai_settings import AISettingsService
    from .services.artifact_service import ArtifactReader
    from .services.audit_service import AuditQueryService
    from .services.dataset_contracts import WorkspaceDatasets
    from .services.job_service import JobQueryService
    from .services.knowledge_derivation_service import KnowledgeDerivationService
    from .services.knowledge_document_lifecycle_service import KnowledgeDocumentLifecycleService
    from .services.knowledge_import_service import KnowledgeImportService
    from .services.knowledge_index_service import KnowledgeIndexService
    from .services.knowledge_task_query import KnowledgeTaskQueryService
    from .services.ml.worker_settings import MLWorkerSettingsService
    from .services.project_workspace import ProjectWorkspaceService


@dataclass(frozen=True)
class Workspace:
    """项目下发起分析，数据集可重复引用，成果通过审计记录追溯，通过 artifact URI 读取。"""

    projects: ProjectWorkspaceService
    conversations: WorkspaceConversations
    datasets: WorkspaceDatasets
    artifacts: ArtifactReader
    audit: AuditQueryService
    jobs: JobQueryService


@dataclass(frozen=True)
class ApplicationServices:
    """宿主观察和基准测试使用的运行中实例。仅在本次应用生命周期内有效。"""

    agent: HeadlessAgentServices
    knowledge_import: KnowledgeImportService
    knowledge_derivation: KnowledgeDerivationService
    knowledge_index: KnowledgeIndexService
    knowledge_tasks: KnowledgeTaskQueryService


@dataclass(frozen=True)
class RuntimeServices:
    """构造时已注册 ML 和知识库处理器。宿主完成装配后才能启动恢复和调度。"""

    workspace: Workspace
    application: ApplicationServices
    ai_settings: AISettingsService
    ml_worker_settings: MLWorkerSettingsService
    knowledge_documents: KnowledgeDocumentLifecycleService

    def start(self) -> None:
        self.application.agent.scheduler.start()
