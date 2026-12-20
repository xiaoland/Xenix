from __future__ import annotations

import logging
from collections.abc import Collection
from pathlib import Path

from sqlalchemy.orm import sessionmaker
from sqlmodel import Session

from ..exceptions import NotFoundError, report_exception
from .dataset_contracts import (
    DatasetAuditInputPresentation,
    DatasetAuditPresentation,
    DatasetSourcePresentation,
)
from .storage.models import (
    DatasetDerivationRow,
    DatasetRow,
)
from .storage.repositories import DatasetRepository, MLTaskRepository

LOGGER = logging.getLogger("xenix.services.dataset")


class DatasetProvenance:
    """Project source metadata and explicit derivation edges without reading table contents."""

    def __init__(self, sessions: sessionmaker[Session], datasets: DatasetRepository) -> None:
        self._session_factory = sessions
        self._datasets = datasets

    def get_dataset_audit(self, dataset_id: int) -> DatasetAuditPresentation | None:
        """Return persisted derivation evidence for one Dataset, if it has any."""

        with self._session_factory() as session:
            dataset = self._datasets.get(session, dataset_id)
            if dataset is None:
                raise NotFoundError(f"Dataset '{dataset_id}' was not found.")
            derivation = self._datasets.get_derivation(session, dataset.id)
            if derivation is None:
                return None
            return self._dataset_audit_presentation(session, dataset, derivation)

    def resolve_dataset_audits_for_tool_calls(
        self,
        tool_call_message_ids: Collection[int],
    ) -> list[DatasetAuditPresentation]:
        """Resolve generated Dataset evidence for a set of originating ToolCalls."""

        requested = {message_id for message_id in tool_call_message_ids if isinstance(message_id, int) and message_id}
        if not requested:
            return []
        with self._session_factory() as session:
            audits: list[DatasetAuditPresentation] = []
            for derivation in self._datasets.list_derivations_by_tool_calls(session, requested):
                dataset = self._datasets.get(session, derivation.dataset_id)
                if dataset is not None:
                    audits.append(self._dataset_audit_presentation(session, dataset, derivation))
            return audits

    def source(self, dataset_id: int) -> DatasetSourcePresentation | None:
        if not isinstance(dataset_id, int) or not dataset_id:
            return None
        try:
            with self._session_factory() as session:
                dataset = self._datasets.get(session, dataset_id)
                if dataset is None or dataset.import_id is None:
                    return None
                imported = self._datasets.get_import(session, dataset.import_id)
                if imported is None or not imported.original_file_name:
                    return None
                file_name = imported.original_file_name.strip()
                if not file_name:
                    return None
                path, open_path = _original_paths(imported.original_path)
                return DatasetSourcePresentation(
                    dataset_id=dataset_id,
                    source_group_id=dataset.import_id,
                    file_name=file_name,
                    original_path=path,
                    open_path=open_path,
                    is_openable=open_path is not None,
                )
        except Exception as exc:
            # Optional enrichment must not make historical conversations unreadable.
            report_exception(exc)
            LOGGER.debug("Unable to resolve source presentation for dataset %s.", dataset_id, exc_info=True)
            return None

    def _dataset_audit_presentation(
        self,
        session: Session,
        dataset: DatasetRow,
        derivation: DatasetDerivationRow,
    ) -> DatasetAuditPresentation:
        input_rows = self._datasets.list_derivation_inputs(session, dataset.id)
        inputs: list[DatasetAuditInputPresentation] = []
        for edge in input_rows:
            source = self._datasets.get(session, edge.input_dataset_id)
            inputs.append(
                DatasetAuditInputPresentation(
                    dataset_id=edge.input_dataset_id,
                    name=source.name if source is not None else str(edge.input_dataset_id),
                    position=edge.input_position,
                    alias=edge.alias,
                )
            )
        return DatasetAuditPresentation(
            dataset_id=dataset.id,
            name=dataset.name,
            generation=self._dataset_generation(session, dataset.id, {}),
            operation_name=derivation.operation_name,
            parameters_payload=dict(derivation.parameters_payload),
            agent_explanation=derivation.agent_explanation,
            tool_call_message_id=derivation.tool_call_message_id,
            created_at=derivation.created_at,
            inputs=inputs,
        )

    def _dataset_generation(
        self,
        session: Session,
        dataset_id: int,
        memo: dict[int, int],
    ) -> int:
        known = memo.get(dataset_id)
        if known is not None:
            return known
        input_ids = self._source_ids(session, dataset_id)
        generation = 1 + max(self._dataset_generation(session, item, memo) for item in input_ids) if input_ids else 0
        memo[dataset_id] = generation
        return generation

    def _source_ids(self, session: Session, dataset_id: int) -> list[int]:
        explicit = self._datasets.list_derivation_input_ids(session, dataset_id)
        if explicit:
            return list(explicit)
        dataset = self._datasets.get(session, dataset_id)
        if dataset is None:
            return []
        if dataset.ml_task_id:
            task = MLTaskRepository().get(session, dataset.ml_task_id)
            sources = list((task.result_payload or {}).get("source_dataset_ids", [])) if task else []
            if sources:
                return sources
        return [dataset.derived_from_dataset_id] if dataset.derived_from_dataset_id else []


def _original_paths(original: str | None) -> tuple[str | None, str | None]:
    """Keep the absolute original for drafts even when the file can no longer be opened."""
    if not original:
        return None, None
    path = Path(original.strip())
    if not path.is_absolute():
        return None, None
    local = str(path)
    try:
        return local, local if path.is_file() else None
    except OSError, ValueError, RuntimeError:
        return local, None
