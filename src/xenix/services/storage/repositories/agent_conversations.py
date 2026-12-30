from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, or_, update
from sqlmodel import Session, col, select

from ....exceptions import ValidationError
from ..models import ConversationCompactionRow, ConversationMessageRow, ConversationThreadRow


class ConversationRepository:
    """Persistence primitives for the Conversation aggregate.

    The repository deliberately has no generic Call/Result mutation helpers. A
    complete LLM emission and its Tool Results are written by the private
    Conversation writer in one transaction.
    """

    def create_thread(self, session: Session, row: ConversationThreadRow) -> ConversationThreadRow:
        session.add(row)
        session.flush()
        session.refresh(row)
        return row

    def get_thread(self, session: Session, thread_id: int) -> ConversationThreadRow | None:
        return session.get(ConversationThreadRow, thread_id)

    def list_threads(self, session: Session) -> list[ConversationThreadRow]:
        statement = select(ConversationThreadRow).order_by(
            ConversationThreadRow.created_at.desc(), ConversationThreadRow.id.desc(),
        )
        return list(session.exec(statement))

    def list_project_threads(self, session: Session, project_id: int) -> list[ConversationThreadRow]:
        statement = select(ConversationThreadRow).where(ConversationThreadRow.project_id == project_id).order_by(
            ConversationThreadRow.created_at.desc(), ConversationThreadRow.id.desc(),
        )
        return list(session.exec(statement))

    def rename_thread(
        self,
        session: Session,
        thread_id: int,
        title: str | None,
        now: datetime,
    ) -> ConversationThreadRow | None:
        row = self.get_thread(session, thread_id)
        if row is None:
            return None
        row.title = title
        row.updated_at = now
        session.add(row)
        session.flush()
        session.refresh(row)
        return row

    def set_initial_title_if_blank(
        self,
        session: Session,
        *,
        thread_id: int,
        title: str,
        now: datetime,
    ) -> ConversationThreadRow | None:
        """Set an automatic initial title only while the Thread is untitled."""

        statement = (
            update(ConversationThreadRow)
            .where(
                ConversationThreadRow.id == thread_id,
                or_(
                    ConversationThreadRow.title.is_(None),
                    func.trim(ConversationThreadRow.title) == "",
                ),
            )
            .values(title=title, updated_at=now)
        )
        session.execute(statement)
        session.flush()
        session.expire_all()
        return self.get_thread(session, thread_id)

    def next_message_sequence(self, session: Session, thread_id: int) -> int:
        statement = select(func.max(col(ConversationMessageRow.sequence_index))).where(
            ConversationMessageRow.thread_id == thread_id
        )
        current = session.exec(statement).one()
        return 0 if current is None else int(current) + 1

    def append_message(self, session: Session, row: ConversationMessageRow) -> ConversationMessageRow:
        if row.kind in {
            "tool_call",
            "tool_result",
        }:
            raise ValidationError("Tool Call/Result messages are committed only by the Conversation writer.")
        session.add(row)
        session.flush()
        session.refresh(row)
        return row

    def get_message(self, session: Session, message_id: int) -> ConversationMessageRow | None:
        return session.get(ConversationMessageRow, message_id)

    def list_messages(self, session: Session, thread_id: int) -> list[ConversationMessageRow]:
        statement = (
            select(ConversationMessageRow)
            .where(ConversationMessageRow.thread_id == thread_id)
            .order_by(ConversationMessageRow.sequence_index)
        )
        return list(session.exec(statement))

    def list_pending(self, session: Session, thread_id: int) -> list[ConversationMessageRow]:
        statement = (
            select(ConversationMessageRow)
            .where(
                ConversationMessageRow.thread_id == thread_id,
                ConversationMessageRow.kind == "pending_llm_sampling",
            )
            .order_by(ConversationMessageRow.sequence_index)
        )
        return list(session.exec(statement))

    def add_compaction(self, session: Session, row: ConversationCompactionRow) -> None:
        session.add(row)
        session.flush()

    def list_compactions(self, session: Session, thread_id: int) -> list[ConversationCompactionRow]:
        statement = (
            select(ConversationCompactionRow)
            .where(ConversationCompactionRow.thread_id == thread_id)
            .order_by(col(ConversationCompactionRow.id))
        )
        return list(session.exec(statement))

    def delete_message_suffix(self, session: Session, rows: list[ConversationMessageRow]) -> None:
        # Tool Results reference their calls, which must exist until the results are deleted.
        for row in rows:
            if row.tool_call_message_id is not None:
                session.delete(row)
        session.flush()
        for row in rows:
            if row.tool_call_message_id is None:
                session.delete(row)
        session.flush()

    def delete_thread(self, session: Session, thread_id: int) -> ConversationThreadRow | None:
        row = self.get_thread(session, thread_id)
        if row is None:
            return None

        self.delete_message_suffix(session, self.list_messages(session, thread_id))
        session.delete(row)
        session.flush()
        return row
