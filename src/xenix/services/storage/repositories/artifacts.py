from __future__ import annotations

from sqlmodel import Session, col, select

from ..models import ArtifactDerivationRow, ArtifactKind, ArtifactRow


class ArtifactRepository:
    def create_derivation(self, session: Session, row: ArtifactDerivationRow) -> None:
        session.add(row)
        session.flush()

    def create(self, session: Session, row: ArtifactRow) -> ArtifactRow:
        session.add(row)
        session.flush()
        session.refresh(row)
        return row

    def get(self, session: Session, artifact_id: int) -> ArtifactRow | None:
        return session.get(ArtifactRow, artifact_id)

    def delete(self, session: Session, artifact_id: int) -> bool:
        row = self.get(session, artifact_id)
        if row is None:
            return False
        derivation = session.get(ArtifactDerivationRow, artifact_id)
        if derivation is not None:
            session.delete(derivation)
            session.flush()
        session.delete(row)
        session.flush()
        return True

    def list_by_kind(self, session: Session, kind: ArtifactKind) -> list[ArtifactRow]:
        """Return artifacts of one kind, newest first."""
        statement = (
            select(ArtifactRow)
            .where(col(ArtifactRow.kind) == kind)
            .order_by(col(ArtifactRow.created_at).desc())
        )
        return list(session.exec(statement))
