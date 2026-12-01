from __future__ import annotations

from sqlmodel import Session, col, select

from ..identity import allocate_ids
from ..models import ProjectRow


class ProjectRepository:
    def create(self, session: Session, row: ProjectRow) -> ProjectRow:
        session.add(row)
        session.flush()
        session.refresh(row)
        return row

    def get(self, session: Session, project_id: int) -> ProjectRow | None:
        return session.get(ProjectRow, project_id)

    def list_workspaces(self, session: Session) -> list[ProjectRow]:
        statement = select(ProjectRow).where(col(ProjectRow.is_workspace).is_(True)).order_by(
            ProjectRow.created_at.desc(), ProjectRow.id.desc(),
        )
        return list(session.exec(statement))

    def default_import_project(self, session: Session) -> ProjectRow:
        statement = select(ProjectRow).where(col(ProjectRow.is_workspace).is_(False)).order_by(
            ProjectRow.created_at, ProjectRow.id,
        ).limit(1)
        existing = session.exec(statement).first()
        if existing is not None:
            return existing
        # Allocating on this transaction acquires the SQLite writer. Another
        # import may have created the destination while this one was waiting.
        project_id = allocate_ids(session.connection())[0]
        existing = session.exec(statement).first()
        if existing is not None:
            return existing
        return self.create(session, ProjectRow(id=project_id, name="Agent Analysis"))
