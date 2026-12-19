"""Read library task history and activity without deciding how attempts appear to users."""

from dataclasses import dataclass

from sqlmodel import Session, col, select

from ..models import KnowledgeDerivationRow, KnowledgeDocumentRow, KnowledgeImportRow, KnowledgeIndexTaskRow

ACTIVE_STATUSES = ("pending", "queued", "running")


@dataclass(frozen=True)
class KnowledgeTaskHistory:
    imports: list[KnowledgeImportRow]
    derivations: list[KnowledgeDerivationRow]
    titles: dict[int, str]
    indexes: list[KnowledgeIndexTaskRow]


class KnowledgeTaskRepository:
    def history(self, session: Session, library_id: str) -> KnowledgeTaskHistory:
        """Read all attempts together so a page boundary cannot detach a retry from its import."""
        imports = session.exec(select(KnowledgeImportRow).where(KnowledgeImportRow.library_id == library_id))
        rows = session.exec(
            select(KnowledgeDerivationRow, KnowledgeDocumentRow.title)
            .join(KnowledgeDocumentRow, col(KnowledgeDocumentRow.id) == col(KnowledgeDerivationRow.document_id))
            .where(KnowledgeDocumentRow.library_id == library_id)
            .order_by(col(KnowledgeDerivationRow.updated_at).desc())
        ).all()
        indexes = session.exec(select(KnowledgeIndexTaskRow).where(KnowledgeIndexTaskRow.library_id == library_id))
        return KnowledgeTaskHistory(
            imports=list(imports),
            derivations=[attempt for attempt, _ in rows],
            titles={attempt.document_id: title for attempt, title in rows},
            indexes=list(indexes),
        )

    def has_active_work(self, session: Session, library_id: str) -> bool:
        imports = select(KnowledgeImportRow.id).where(
            KnowledgeImportRow.library_id == library_id,
            col(KnowledgeImportRow.status).in_(ACTIVE_STATUSES),
        )
        derivations = (
            select(KnowledgeDerivationRow.id)
            .join(KnowledgeDocumentRow, col(KnowledgeDocumentRow.id) == col(KnowledgeDerivationRow.document_id))
            .where(
                KnowledgeDocumentRow.library_id == library_id,
                col(KnowledgeDerivationRow.status).in_(ACTIVE_STATUSES),
            )
        )
        indexes = select(KnowledgeIndexTaskRow.id).where(
            KnowledgeIndexTaskRow.library_id == library_id,
            col(KnowledgeIndexTaskRow.status).in_(ACTIVE_STATUSES),
        )
        return session.exec(select(imports.exists() | derivations.exists() | indexes.exists())).one()
