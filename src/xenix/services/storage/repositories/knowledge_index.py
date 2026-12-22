from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import text
from sqlmodel import Session, select

from ..knowledge_projection import (
    CORPUS_FINGERPRINT_SCHEMA,
    RETRIEVAL_PROJECTION_VERSION,
    KnowledgeProjectionIdentity,
    KnowledgeProjectionMetadata,
    KnowledgeProjectionSnapshot,
    KnowledgeProjectionUnit,
)
from ..models import (
    KnowledgeDocumentRow,
    KnowledgeIndexTaskRow,
    KnowledgeUnitRow,
    KnowledgeVectorGenerationRow,
)


class KnowledgeIndexRepository:
    """Read the published projection and maintain its keyword/vector indexes and jobs."""

    def list_current_projection_metadata(
        self,
        session: Session,
        *,
        library_id: str,
    ) -> list[KnowledgeProjectionMetadata]:
        rows = session.exec(
            select(
                KnowledgeDocumentRow.id,
                KnowledgeDocumentRow.retrieval_generation_id,
                KnowledgeDocumentRow.retrieval_projection_version,
                KnowledgeDocumentRow.retrieval_content_fingerprint,
                KnowledgeDocumentRow.retrieval_unit_count,
            )
            .where(
                KnowledgeDocumentRow.library_id == library_id,
                KnowledgeDocumentRow.active.is_(True),
                KnowledgeDocumentRow.retrieval_status == "ready",
                KnowledgeDocumentRow.retrieval_projection_version == RETRIEVAL_PROJECTION_VERSION,
                KnowledgeDocumentRow.retrieval_generation_id.is_not(None),
                KnowledgeDocumentRow.retrieval_content_fingerprint.is_not(None),
                KnowledgeDocumentRow.retrieval_unit_count > 0,
            )
            .order_by(KnowledgeDocumentRow.id)
        )
        return [
            KnowledgeProjectionMetadata(
                document_id=int(row[0]),
                retrieval_generation_id=int(row[1]),
                projection_version=int(row[2]),
                content_fingerprint=str(row[3]),
                unit_count=int(row[4]),
            )
            for row in rows
        ]

    def current_projection_identity(
        self,
        session: Session,
        *,
        library_id: str,
    ) -> KnowledgeProjectionIdentity:
        metadata = tuple(self.list_current_projection_metadata(session, library_id=library_id))
        unit_ids = tuple(
            session.exec(
                select(KnowledgeUnitRow.id)
                .join(KnowledgeDocumentRow, KnowledgeDocumentRow.id == KnowledgeUnitRow.document_id)
                .where(
                    KnowledgeDocumentRow.id.in_([item.document_id for item in metadata]),
                    KnowledgeUnitRow.canonical_generation_id == KnowledgeDocumentRow.retrieval_generation_id,
                )
                .order_by(KnowledgeUnitRow.document_id, KnowledgeUnitRow.ordinal, KnowledgeUnitRow.id)
            )
        )
        return KnowledgeProjectionIdentity(metadata, unit_ids)

    def load_projection_snapshot(
        self,
        session: Session,
        *,
        library_id: str,
    ) -> KnowledgeProjectionSnapshot:
        """Read projection metadata and bodies from one SQLite snapshot/query."""

        rows = session.execute(
            text(
                "SELECT d.id AS document_id, "
                "d.retrieval_generation_id AS retrieval_generation_id, "
                "d.retrieval_projection_version AS projection_version, "
                "d.retrieval_content_fingerprint AS content_fingerprint, "
                "d.retrieval_unit_count AS declared_unit_count, "
                "u.id AS unit_id, u.canonical_generation_id AS unit_generation_id, "
                "u.ordinal AS unit_ordinal, u.text AS unit_text "
                "FROM knowledge_document AS d "
                "LEFT JOIN knowledge_unit AS u ON u.document_id=d.id "
                "AND u.canonical_generation_id=d.retrieval_generation_id "
                "WHERE d.library_id=:library_id AND d.active=1 "
                "AND d.retrieval_status='ready' "
                "AND d.retrieval_projection_version=:projection_version "
                "AND d.retrieval_generation_id IS NOT NULL "
                "AND d.retrieval_content_fingerprint IS NOT NULL "
                "AND d.retrieval_unit_count > 0 "
                "ORDER BY d.id, u.ordinal, u.id"
            ),
            {
                "library_id": library_id,
                "projection_version": RETRIEVAL_PROJECTION_VERSION,
            },
        ).mappings()
        metadata: list[KnowledgeProjectionMetadata] = []
        units: list[KnowledgeProjectionUnit] = []
        seen_documents: set[int] = set()
        for row in rows:
            document_id = int(row["document_id"])
            generation_id = int(row["retrieval_generation_id"])
            if document_id not in seen_documents:
                metadata.append(
                    KnowledgeProjectionMetadata(
                        document_id=document_id,
                        retrieval_generation_id=generation_id,
                        projection_version=int(row["projection_version"]),
                        content_fingerprint=str(row["content_fingerprint"]),
                        unit_count=int(row["declared_unit_count"]),
                    )
                )
                seen_documents.add(document_id)
            if row["unit_id"] is None:
                continue
            units.append(
                KnowledgeProjectionUnit(
                    id=int(row["unit_id"]),
                    document_id=document_id,
                    canonical_generation_id=int(row["unit_generation_id"]),
                    ordinal=int(row["unit_ordinal"]),
                    text=str(row["unit_text"]),
                )
            )
        return KnowledgeProjectionSnapshot(
            identity=KnowledgeProjectionIdentity(tuple(metadata), tuple(unit.id for unit in units)),
            units=tuple(units),
        )

    def keyword_index_counts(
        self,
        session: Session,
        *,
        library_id: str,
    ) -> tuple[int, int]:
        params = {
            "library_id": library_id,
            "projection_version": RETRIEVAL_PROJECTION_VERSION,
        }
        current = int(
            session.execute(
                text(
                    "SELECT COUNT(*) FROM knowledge_unit AS u "
                    "JOIN knowledge_document AS d ON d.id=u.document_id "
                    "WHERE d.library_id=:library_id AND d.active=1 "
                    "AND d.retrieval_status='ready' "
                    "AND d.retrieval_projection_version=:projection_version "
                    "AND u.canonical_generation_id=d.retrieval_generation_id"
                ),
                params,
            ).scalar_one()
        )
        indexed = int(
            session.execute(
                text(
                    "SELECT COUNT(*) FROM knowledge_unit_fts AS f "
                    "JOIN knowledge_unit AS u ON u.id=f.unit_id "
                    "JOIN knowledge_document AS d ON d.id=u.document_id "
                    "WHERE d.library_id=:library_id AND d.active=1 "
                    "AND d.retrieval_status='ready' "
                    "AND d.retrieval_projection_version=:projection_version "
                    "AND u.canonical_generation_id=d.retrieval_generation_id"
                ),
                params,
            ).scalar_one()
        )
        return current, indexed

    def rebuild_keyword_index(
        self,
        session: Session,
        *,
        library_id: str,
    ) -> int:
        session.execute(
            text(
                "DELETE FROM knowledge_unit_fts WHERE unit_id IN ("
                "SELECT u.id FROM knowledge_unit AS u "
                "JOIN knowledge_document AS d ON d.id=u.document_id "
                "WHERE d.library_id=:library_id)"
            ),
            {"library_id": library_id},
        )
        result = session.execute(
            text(
                "INSERT INTO knowledge_unit_fts(unit_id, title, search_text) "
                "SELECT u.id, d.title, u.search_text "
                "FROM knowledge_unit AS u "
                "JOIN knowledge_document AS d ON d.id=u.document_id "
                "WHERE d.library_id=:library_id AND d.active=1 "
                "AND d.retrieval_status='ready' "
                "AND d.retrieval_projection_version=:projection_version "
                "AND u.canonical_generation_id=d.retrieval_generation_id"
            ),
            {
                "library_id": library_id,
                "projection_version": RETRIEVAL_PROJECTION_VERSION,
            },
        )
        return max(0, int(result.rowcount or 0))

    def list_vector_generations(
        self,
        session: Session,
        *,
        library_id: str,
        profile_fingerprint: str,
        corpus_fingerprint: str,
    ) -> list[KnowledgeVectorGenerationRow]:
        return list(
            session.exec(
                select(KnowledgeVectorGenerationRow)
                .where(
                    KnowledgeVectorGenerationRow.library_id == library_id,
                    KnowledgeVectorGenerationRow.profile_fingerprint == profile_fingerprint,
                    KnowledgeVectorGenerationRow.corpus_fingerprint == corpus_fingerprint,
                    KnowledgeVectorGenerationRow.corpus_fingerprint_schema == CORPUS_FINGERPRINT_SCHEMA,
                )
                .order_by(KnowledgeVectorGenerationRow.created_at.desc())
            )
        )

    def create_vector_generation(
        self,
        session: Session,
        row: KnowledgeVectorGenerationRow,
    ) -> KnowledgeVectorGenerationRow:
        session.add(row)
        session.flush()
        session.refresh(row)
        return row

    def list_all_vector_generations(
        self,
        session: Session,
    ) -> list[KnowledgeVectorGenerationRow]:
        return list(
            session.exec(
                select(KnowledgeVectorGenerationRow).order_by(
                    KnowledgeVectorGenerationRow.created_at,
                    KnowledgeVectorGenerationRow.id,
                )
            )
        )

    def delete_vector_generation(
        self,
        session: Session,
        generation_id: int,
    ) -> bool:
        row = session.get(KnowledgeVectorGenerationRow, generation_id)
        if row is None:
            return False
        session.delete(row)
        session.flush()
        return True

    def create_index_task(
        self,
        session: Session,
        row: KnowledgeIndexTaskRow,
    ) -> KnowledgeIndexTaskRow:
        session.add(row)
        session.flush()
        session.refresh(row)
        return row

    def get_index_task(
        self,
        session: Session,
        task_id: int,
    ) -> KnowledgeIndexTaskRow | None:
        return session.get(KnowledgeIndexTaskRow, task_id)

    def save_index_task(
        self,
        session: Session,
        row: KnowledgeIndexTaskRow,
    ) -> KnowledgeIndexTaskRow:
        session.add(row)
        session.flush()
        session.refresh(row)
        return row

    def list_index_tasks(
        self,
        session: Session,
        *,
        library_id: str | None,
        statuses: Sequence[str] | None = None,
    ) -> list[KnowledgeIndexTaskRow]:
        statement = select(KnowledgeIndexTaskRow)
        if library_id is not None:
            statement = statement.where(KnowledgeIndexTaskRow.library_id == library_id)
        if statuses:
            statement = statement.where(KnowledgeIndexTaskRow.status.in_(statuses))
        return list(
            session.exec(
                statement.order_by(
                    KnowledgeIndexTaskRow.created_at.desc(),
                    KnowledgeIndexTaskRow.id.desc(),
                )
            )
        )
