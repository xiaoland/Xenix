from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import text
from sqlmodel import Session, select

from ..knowledge_projection import (
    RETRIEVAL_PROJECTION_VERSION,
)
from ..models import (
    KnowledgeCanonicalGenerationRow,
    KnowledgeDerivationRow,
    KnowledgeDocumentRow,
    KnowledgeImportRow,
    KnowledgeUnitRow,
)


class KnowledgeRepository:
    """Own document membership, canonical generations, import attempts and publication of units."""

    def create_document(self, session: Session, row: KnowledgeDocumentRow) -> KnowledgeDocumentRow:
        session.add(row)
        session.flush()
        session.refresh(row)
        return row

    def get_document(self, session: Session, document_id: int) -> KnowledgeDocumentRow | None:
        return session.get(KnowledgeDocumentRow, document_id)

    def get_document_by_source_sha256(
        self,
        session: Session,
        *,
        library_id: str,
        source_sha256: str,
        include_inactive: bool = False,
    ) -> KnowledgeDocumentRow | None:
        statement = select(KnowledgeDocumentRow).where(
            KnowledgeDocumentRow.library_id == library_id,
            KnowledgeDocumentRow.source_sha256 == source_sha256,
        )
        if not include_inactive:
            statement = statement.where(KnowledgeDocumentRow.active.is_(True))
        return session.exec(statement).first()

    def list_documents(
        self,
        session: Session,
        *,
        library_id: str,
    ) -> list[KnowledgeDocumentRow]:
        return list(
            session.exec(
                select(KnowledgeDocumentRow)
                .where(
                    KnowledgeDocumentRow.library_id == library_id,
                    KnowledgeDocumentRow.active.is_(True),
                )
                .order_by(
                    KnowledgeDocumentRow.updated_at.desc(),
                    KnowledgeDocumentRow.title,
                    KnowledgeDocumentRow.id,
                )
            )
        )

    def deactivate_document_membership(
        self,
        session: Session,
        *,
        library_id: str,
        document_id: int,
        updated_at: datetime,
    ) -> bool:
        result = session.execute(
            text(
                "UPDATE knowledge_document "
                "SET active=0, updated_at=:updated_at "
                "WHERE id=:document_id AND library_id=:library_id AND active=1 "
                "AND NOT EXISTS ("
                "SELECT 1 FROM knowledge_import AS i "
                "WHERE (i.document_id=:document_id "
                "OR i.planned_document_id=:document_id) "
                "AND i.status IN ('pending', 'queued', 'running')"
                ") "
                "AND NOT EXISTS ("
                "SELECT 1 FROM knowledge_derivation AS d "
                "WHERE d.document_id=:document_id "
                "AND d.status IN ('pending', 'queued', 'running')"
                ")"
            ),
            {
                "document_id": document_id,
                "library_id": library_id,
                "updated_at": updated_at,
            },
        )
        return int(result.rowcount or 0) == 1

    def document_has_active_work(
        self,
        session: Session,
        *,
        document_id: int,
    ) -> bool:
        row = session.execute(
            text(
                "SELECT EXISTS("
                "SELECT 1 FROM knowledge_import AS i "
                "WHERE (i.document_id=:document_id "
                "OR i.planned_document_id=:document_id) "
                "AND i.status IN ('pending', 'queued', 'running') "
                "UNION ALL "
                "SELECT 1 FROM knowledge_derivation AS d "
                "WHERE d.document_id=:document_id "
                "AND d.status IN ('pending', 'queued', 'running')"
                ")"
            ),
            {"document_id": document_id},
        ).first()
        return bool(row and row[0])

    def replace_units(
        self,
        session: Session,
        *,
        document: KnowledgeDocumentRow,
        units: Sequence[KnowledgeUnitRow],
    ) -> None:
        """Replace a document's units and their FTS rows in one operation.

        knowledge_unit_fts is a manually-maintained FTS5 shadow table with no
        triggers and no external-content binding: every unit insert/delete must be
        mirrored here or keyword search silently returns stale/missing hits.
        """
        old_ids = list(session.exec(select(KnowledgeUnitRow.id).where(KnowledgeUnitRow.document_id == document.id)))
        if old_ids:
            for unit_id in old_ids:
                session.execute(
                    text("DELETE FROM knowledge_unit_fts WHERE unit_id=:unit_id"),
                    {"unit_id": unit_id},
                )
            for row in session.exec(select(KnowledgeUnitRow).where(KnowledgeUnitRow.document_id == document.id)):
                session.delete(row)
            session.flush()
        for unit in units:
            session.add(unit)
        session.flush()
        for unit in units:
            session.execute(
                text(
                    "INSERT INTO knowledge_unit_fts(unit_id, title, search_text) "
                    "VALUES (:unit_id, :title, :search_text)"
                ),
                {"unit_id": unit.id, "title": document.title, "search_text": unit.search_text},
            )

    def search_unit_ids(
        self,
        session: Session,
        *,
        fts_query: str,
        library_id: str,
        document_ids: Sequence[int],
        limit: int,
    ) -> list[int]:
        sql = (
            "SELECT f.unit_id FROM knowledge_unit_fts AS f "
            "JOIN knowledge_unit AS u ON u.id=f.unit_id "
            "JOIN knowledge_document AS d ON d.id=u.document_id "
            "WHERE knowledge_unit_fts MATCH :query AND d.active=1 "
            "AND d.library_id=:library_id "
            "AND d.retrieval_status='ready' "
            "AND d.retrieval_projection_version=:projection_version "
            "AND u.canonical_generation_id=d.retrieval_generation_id "
        )
        params: dict[str, object] = {
            "query": fts_query,
            "library_id": library_id,
            "limit": limit,
            "projection_version": RETRIEVAL_PROJECTION_VERSION,
        }
        if document_ids:
            placeholders = ", ".join(f":document_{index}" for index in range(len(document_ids)))
            sql += f"AND d.id IN ({placeholders}) "
            params.update({f"document_{index}": value for index, value in enumerate(document_ids)})
        sql += "ORDER BY bm25(knowledge_unit_fts) LIMIT :limit"
        return [int(row[0]) for row in session.execute(text(sql), params)]

    def get_units(self, session: Session, unit_ids: Sequence[int]) -> list[KnowledgeUnitRow]:
        if not unit_ids:
            return []
        rows = list(session.exec(select(KnowledgeUnitRow).where(KnowledgeUnitRow.id.in_(unit_ids))))
        by_id = {row.id: row for row in rows}
        return [by_id[unit_id] for unit_id in unit_ids if unit_id in by_id]

    def get_documents(
        self,
        session: Session,
        document_ids: Sequence[int],
    ) -> dict[int, KnowledgeDocumentRow]:
        if not document_ids:
            return {}
        rows = session.exec(
            select(KnowledgeDocumentRow).where(KnowledgeDocumentRow.id.in_(list(dict.fromkeys(document_ids))))
        )
        return {row.id: row for row in rows}

    def list_current_units(
        self,
        session: Session,
        *,
        library_id: str,
    ) -> list[KnowledgeUnitRow]:
        return list(
            session.exec(
                select(KnowledgeUnitRow)
                .join(
                    KnowledgeDocumentRow,
                    KnowledgeDocumentRow.id == KnowledgeUnitRow.document_id,
                )
                .where(
                    KnowledgeDocumentRow.library_id == library_id,
                    KnowledgeDocumentRow.active.is_(True),
                    KnowledgeDocumentRow.retrieval_status == "ready",
                    KnowledgeDocumentRow.retrieval_projection_version == RETRIEVAL_PROJECTION_VERSION,
                    KnowledgeUnitRow.canonical_generation_id == KnowledgeDocumentRow.retrieval_generation_id,
                )
                .order_by(
                    KnowledgeUnitRow.document_id,
                    KnowledgeUnitRow.ordinal,
                    KnowledgeUnitRow.id,
                )
            )
        )

    def create_import(
        self,
        session: Session,
        row: KnowledgeImportRow,
    ) -> KnowledgeImportRow:
        session.add(row)
        session.flush()
        session.refresh(row)
        return row

    def get_import(self, session: Session, import_id: int) -> KnowledgeImportRow | None:
        return session.get(KnowledgeImportRow, import_id)

    def list_imports(
        self,
        session: Session,
        *,
        library_id: str,
    ) -> list[KnowledgeImportRow]:
        return list(
            session.exec(
                select(KnowledgeImportRow)
                .where(KnowledgeImportRow.library_id == library_id)
                .order_by(KnowledgeImportRow.created_at.desc())
            )
        )

    def list_imports_by_status(
        self,
        session: Session,
        *,
        statuses: Sequence[str],
    ) -> list[KnowledgeImportRow]:
        normalized = list(dict.fromkeys(str(status) for status in statuses if str(status)))
        if not normalized:
            return []
        return list(
            session.exec(
                select(KnowledgeImportRow)
                .where(KnowledgeImportRow.status.in_(normalized))
                .order_by(KnowledgeImportRow.created_at, KnowledgeImportRow.id)
            )
        )

    def save_import(
        self,
        session: Session,
        row: KnowledgeImportRow,
    ) -> KnowledgeImportRow:
        session.add(row)
        session.flush()
        session.refresh(row)
        return row

    def list_all_imports(self, session: Session) -> list[KnowledgeImportRow]:
        return list(session.exec(select(KnowledgeImportRow).order_by(KnowledgeImportRow.created_at.desc())))

    def get_import_retry_of(
        self,
        session: Session,
        *,
        retry_of_id: int,
    ) -> KnowledgeImportRow | None:
        return session.exec(
            select(KnowledgeImportRow)
            .where(KnowledgeImportRow.retry_of == retry_of_id)
            .order_by(KnowledgeImportRow.created_at.desc())
        ).first()

    def max_attempt_number(
        self,
        session: Session,
        *,
        planned_document_id: int,
        excluding_import_id: int | None = None,
    ) -> int:
        from sqlalchemy import func

        statement = select(func.max(KnowledgeImportRow.attempt_number)).where(
            KnowledgeImportRow.planned_document_id == planned_document_id
        )
        if excluding_import_id is not None:
            statement = statement.where(KnowledgeImportRow.id != excluding_import_id)
        return session.exec(statement).first() or 0

    def list_all_documents(self, session: Session) -> list[KnowledgeDocumentRow]:
        return list(session.exec(select(KnowledgeDocumentRow)))

    def list_all_canonical_generations(
        self,
        session: Session,
    ) -> list[KnowledgeCanonicalGenerationRow]:
        return list(session.exec(select(KnowledgeCanonicalGenerationRow)))

    def create_canonical_generation(
        self,
        session: Session,
        row: KnowledgeCanonicalGenerationRow,
    ) -> KnowledgeCanonicalGenerationRow:
        session.add(row)
        session.flush()
        session.refresh(row)
        return row

    def get_canonical_generation(
        self,
        session: Session,
        generation_id: int,
    ) -> KnowledgeCanonicalGenerationRow | None:
        return session.get(KnowledgeCanonicalGenerationRow, generation_id)

    def get_current_canonical_generation(
        self,
        session: Session,
        *,
        document_id: int,
    ) -> KnowledgeCanonicalGenerationRow | None:
        document = self.get_document(session, document_id)
        if document is None:
            return None
        return self.get_canonical_generation(session, document.canonical_generation_id)

    def list_canonical_generations(
        self,
        session: Session,
        *,
        document_id: int,
    ) -> list[KnowledgeCanonicalGenerationRow]:
        return list(
            session.exec(
                select(KnowledgeCanonicalGenerationRow)
                .where(KnowledgeCanonicalGenerationRow.document_id == document_id)
                .order_by(KnowledgeCanonicalGenerationRow.created_at.desc())
            )
        )

    def create_derivation(
        self,
        session: Session,
        row: KnowledgeDerivationRow,
    ) -> KnowledgeDerivationRow:
        session.add(row)
        session.flush()
        session.refresh(row)
        return row

    def get_derivation(
        self,
        session: Session,
        derivation_id: int,
    ) -> KnowledgeDerivationRow | None:
        return session.get(KnowledgeDerivationRow, derivation_id)

    def list_derivations(
        self,
        session: Session,
        *,
        document_id: int,
        canonical_generation_id: int | None = None,
    ) -> list[KnowledgeDerivationRow]:
        statement = select(KnowledgeDerivationRow).where(KnowledgeDerivationRow.document_id == document_id)
        if canonical_generation_id is not None:
            statement = statement.where(KnowledgeDerivationRow.canonical_generation_id == canonical_generation_id)
        return list(
            session.exec(
                statement.order_by(
                    KnowledgeDerivationRow.created_at.desc(),
                    KnowledgeDerivationRow.id,
                )
            )
        )

    def save_derivation(
        self,
        session: Session,
        row: KnowledgeDerivationRow,
    ) -> KnowledgeDerivationRow:
        session.add(row)
        session.flush()
        session.refresh(row)
        return row

    def set_document_retrieval_state(
        self,
        session: Session,
        *,
        document: KnowledgeDocumentRow,
        generation_id: int | None,
        status: str,
    ) -> KnowledgeDocumentRow:
        document.retrieval_generation_id = generation_id
        document.retrieval_status = status
        session.add(document)
        session.flush()
        session.refresh(document)
        return document
