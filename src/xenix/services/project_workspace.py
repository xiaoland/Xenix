"""Commands and read model for named analysis projects."""

from dataclasses import dataclass

from sqlalchemy.orm import sessionmaker
from sqlmodel import Session

from ..exceptions import NotFoundError, ValidationError
from .storage.models import ConversationThreadRow, DatasetRow, ProjectRow
from .storage.repositories import ConversationRepository, DatasetRepository, ProjectRepository


@dataclass(frozen=True)
class ProjectOverview:
    """会话按当前归属列出，数据按登记项目列出。项目成果另由 AuditQueryService 按生成会话汇总。"""

    project: ProjectRow
    conversations: tuple[ConversationThreadRow, ...]
    datasets: tuple[DatasetRow, ...]


class ProjectWorkspaceService:
    """管理用户命名的项目。没有选择项目时，会话可以独立存在，导入的数据使用默认存储项目。"""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory
        self._projects = ProjectRepository()
        self._conversations = ConversationRepository()
        self._datasets = DatasetRepository()

    def list_projects(self) -> list[ProjectRow]:
        with self._session_factory() as session:
            return self._projects.list_workspaces(session)

    def create_project(self, name: str) -> ProjectRow:
        name = name.strip()
        if not name:
            raise ValidationError("Enter a project name.")
        with self._session_factory() as session:
            project = self._projects.create(session, ProjectRow(name=name, is_workspace=True))
            session.commit()
            return project

    def get_project(self, project_id: int) -> ProjectRow:
        with self._session_factory() as session:
            return self._get_workspace(session, project_id)

    def overview(self, project_id: int) -> ProjectOverview:
        with self._session_factory() as session:
            return ProjectOverview(
                project=self._get_workspace(session, project_id),
                conversations=tuple(self._conversations.list_project_threads(session, project_id)),
                datasets=tuple(self._datasets.list_by_project(session, project_id)),
            )

    def _get_workspace(self, session: Session, project_id: int) -> ProjectRow:
        project = self._projects.get(session, project_id)
        if project is None or not project.is_workspace:
            raise NotFoundError(f"Project '{project_id}' was not found.")
        return project
