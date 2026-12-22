from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, update
from sqlmodel import Session, col, select

from ..models import MLTaskArtifactRow, MLTaskRow, MLTaskStatus


class MLTaskRepository:
    def create(self, session: Session, row: MLTaskRow) -> MLTaskRow:
        session.add(row)
        session.flush()
        session.refresh(row)
        return row

    def get(self, session: Session, ml_task_id: int) -> MLTaskRow | None:
        return session.get(MLTaskRow, ml_task_id)

    def by_id(self, session: Session, task_ids: list[int]) -> dict[int, MLTaskRow]:
        statement = select(MLTaskRow).where(col(MLTaskRow.id).in_(task_ids))
        return {row.id: row for row in session.exec(statement)}

    def list_by_dataset(self, session: Session, dataset_id: int) -> list[MLTaskRow]:
        statement = (
            select(MLTaskRow)
            .where(MLTaskRow.dataset_id == dataset_id)
            .order_by(MLTaskRow.created_at)
        )
        return list(session.exec(statement))

    def update_status(
        self,
        session: Session,
        ml_task_id: int,
        from_statuses: tuple[MLTaskStatus, ...],
        to_status: MLTaskStatus,
        now: datetime,
        error_summary: str | None = None,
    ) -> MLTaskRow | None:
        """Claim the transition in the caller's transaction."""
        values: dict[str, Any] = {"status": to_status, "updated_at": now}
        if to_status is MLTaskStatus.RUNNING:
            values["started_at"] = func.coalesce(MLTaskRow.started_at, now)
        else:
            values.update(finished_at=now, error_summary=error_summary)
        statement = (
            update(MLTaskRow)
            .where(col(MLTaskRow.id) == ml_task_id, col(MLTaskRow.status).in_(from_statuses))
            .values(**values)
            .returning(MLTaskRow)
        )
        return session.execute(statement).scalar_one_or_none()

    def save_result(
        self,
        session: Session,
        row: MLTaskRow,
        result_payload: dict[str, Any],
        artifacts: list[MLTaskArtifactRow],
    ) -> MLTaskRow:
        row.result_payload = result_payload
        session.add(row)
        session.add_all(artifacts)
        session.flush()
        session.refresh(row)
        return row

    def list_artifacts(self, session: Session, ml_task_id: int) -> list[MLTaskArtifactRow]:
        statement = (
            select(MLTaskArtifactRow)
            .where(MLTaskArtifactRow.ml_task_id == ml_task_id)
            .order_by(MLTaskArtifactRow.created_at)
        )
        return list(session.exec(statement))
