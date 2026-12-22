from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlmodel import Session

from ...exceptions import ValidationError, report_exception
from ..artifact_service import ArtifactService, RegisterArtifactInput
from ..knowledge_canonical import CanonicalIdentity
from ..knowledge_content_store import KnowledgeContentStore, StoredKnowledgeSource
from ..knowledge_pipeline import MAX_SOURCE_BYTES, FileProbe, FileProbeResult
from ..storage.identity import reserve_ids
from ..storage.models import (
    ArtifactKind,
    ArtifactRow,
    KnowledgeDocumentRow,
    KnowledgeImportRow,
    utc_now,
)
from .attempts import ImportAttempts

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class SourceSnapshots:
    """Register the immutable source once. Retries verify the registered snapshot."""

    attempts: ImportAttempts
    artifacts: ArtifactService
    store: KnowledgeContentStore
    probe: FileProbe
    corpus_changed_notifier: Callable[[str], object] | None

    def prepare(self, import_id: int) -> tuple[Path, CanonicalIdentity] | None:
        if not self.attempts.advance(import_id, status="running", phase="snapshot"):
            return None
        self.attempts.log_event(
            import_id,
            phase="snapshot",
            event_code="source_snapshot_started",
        )
        with self.attempts.sessions() as session:
            row = self.attempts.repository.get_import(session, import_id)
            if row is None or row.status == "cancelled":
                return None
            artifact = session.get(ArtifactRow, row.source_artifact_id) if row.source_artifact_id else None
            existing_artifact_path = Path(artifact.absolute_path) if artifact is not None else None
            expected_sha256 = row.source_sha256

        if artifact is None:
            source_reference = self.attempts.take_source_path(import_id)
            if source_reference is None:
                raise ValidationError(
                    "Select the source file again to retry this import.",
                    error_code="knowledge_source_reselection_required",
                    retryable=True,
                )
            self.attempts.raise_if_cancelled(import_id)
            snapshot = self.store.snapshot_source(
                source_reference,
                maximum_bytes=MAX_SOURCE_BYTES,
            )
            authoritative = self.probe.probe(snapshot.path)
            self.attempts.raise_if_cancelled(import_id)
            if not self._register(import_id, snapshot, authoritative):
                return None
            self.attempts.log_event(
                import_id,
                phase="snapshot",
                event_code="source_snapshot_published",
            )
            source_path = snapshot.path
            probed = authoritative
        else:
            if expected_sha256 is None or existing_artifact_path is None:
                raise ValidationError("Knowledge import identity is incomplete.")
            source = self.store.verify_source_snapshot(
                existing_artifact_path,
                expected_sha256=expected_sha256,
            )
            source_path = source.path
            probed = self.probe.probe(source_path)
            self.attempts.log_event(
                import_id,
                phase="snapshot",
                event_code="source_snapshot_verified",
            )

        self.attempts.advance(import_id, status="running", phase="probing")
        self.attempts.log_event(import_id, phase="probing", event_code="source_probed")
        with self.attempts.sessions() as session:
            row = self.attempts.repository.get_import(session, import_id)
            if row is None or row.status == "cancelled" or not row.source_artifact_id:
                return None
            if not row.planned_document_id or not row.source_sha256:
                raise ValidationError("Knowledge import identity is incomplete.")
        self.attempts.raise_if_cancelled(import_id)
        identity = CanonicalIdentity(
            library_id=row.library_id,
            document_id=row.planned_document_id,
            import_id=row.id,
            canonical_generation_id=reserve_ids(self.attempts.sessions)[0],
            source_artifact_id=row.source_artifact_id,
            source_sha256=row.source_sha256,
            source_format=row.source_format,
            media_type=probed.media_type,
            title=Path(row.original_file_name).stem,
            display_name=row.original_file_name,
            attempt_number=row.attempt_number,
        )
        return source_path, identity

    def _register(self, import_id: int, snapshot: StoredKnowledgeSource, authoritative: FileProbeResult) -> bool:
        with self.attempts.sessions() as session:
            row = self.attempts.repository.get_import(session, import_id)
            if row is None or row.status == "cancelled":
                return False
            existing = self.attempts.repository.get_document_by_source_sha256(
                session,
                library_id=row.library_id,
                source_sha256=snapshot.sha256,
                include_inactive=True,
            )
            if existing is not None:
                row.source_sha256 = snapshot.sha256
                row.source_format = authoritative.source_format
                row.retryable = False
                self._reuse(session, row, existing)
                return False
            artifact = self.artifacts.register_artifact_in_session(
                session,
                RegisterArtifactInput(
                    title=row.original_file_name,
                    absolute_path=str(snapshot.path),
                    kind=ArtifactKind.FILE,
                    mime_type=authoritative.media_type,
                    metadata_payload={
                        "knowledge_source_sha256": snapshot.sha256,
                        "original_file_name": row.original_file_name,
                        "source_format": authoritative.source_format,
                    },
                ),
            )
            row.source_sha256 = snapshot.sha256
            row.source_format = authoritative.source_format
            row.source_artifact_id = artifact.id
            row.phase = "probing"
            row.updated_at = utc_now()
            self.attempts.repository.save_import(session, row)
            session.commit()
        return True

    def _reuse(self, session: Session, row: KnowledgeImportRow, existing: KnowledgeDocumentRow) -> None:
        import_id = row.id
        was_inactive = not existing.active
        if was_inactive:
            existing.active = True
            existing.updated_at = utc_now()
            session.add(existing)
        self.attempts.reuse_document(session, row, existing)
        self.attempts.log_event(
            import_id,
            phase="completed",
            event_code=("document_reactivated" if was_inactive else "document_reused"),
        )
        if was_inactive and self.corpus_changed_notifier is not None:
            try:
                self.corpus_changed_notifier(row.library_id)
            except Exception as exc:
                report_exception(exc)
                LOGGER.warning(
                    "Knowledge index notification deferred to startup recovery",
                    extra={"event_name": "knowledge.index.notification_deferred"},
                )


def path_is_lexically_within(candidate: Path, root: Path) -> bool:
    try:
        absolute_candidate = Path(os.path.abspath(candidate.expanduser()))
        absolute_root = Path(os.path.abspath(root.expanduser()))
        absolute_candidate.relative_to(absolute_root)
    except OSError, ValueError:
        return False
    return True


def is_current_source_cas_reference(candidate: Path, root: Path) -> bool:
    if not path_is_lexically_within(candidate, root):
        return False
    absolute_candidate = Path(os.path.abspath(candidate.expanduser()))
    absolute_root = Path(os.path.abspath(root.expanduser()))
    relative = absolute_candidate.relative_to(absolute_root)
    parts = relative.parts
    if len(parts) != 6 or parts[:2] != ("objects", "source"):
        return False
    digest = parts[4]
    return bool(
        len(digest) == 64
        and all(character in "0123456789abcdef" for character in digest)
        and parts[2] == digest[:2]
        and parts[3] == digest[2:4]
        and (parts[5] == "source" or parts[5].startswith("source."))
    )
