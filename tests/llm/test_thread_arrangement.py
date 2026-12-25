from __future__ import annotations

import math
from datetime import datetime, timedelta

from xenix.services.llm import LLMConversationService
from xenix.services.llm.thread_order import arrange, rank_between
from xenix.services.storage.models import ConversationThreadRow, ProjectRow

_START = datetime(2026, 12, 1, 9, 0, 0)


def _seed(storage, titles: list[str], *, project_id: int | None = None) -> list[int]:
    with storage.session_factory() as session:
        rows = [
            ConversationThreadRow(title=title, project_id=project_id, created_at=_START + timedelta(minutes=index))
            for index, title in enumerate(titles)
        ]
        session.add_all(rows)
        session.commit()
        return [row.id for row in rows]


def _titles(conversation: LLMConversationService) -> list[str]:
    return [row.title for row in arrange(conversation.list_threads())]


def test_creation_time_orders_threads_until_one_is_pinned_or_dragged(storage) -> None:
    conversation = LLMConversationService(session_factory=storage.session_factory)
    a, b, c, d = _seed(storage, ["a", "b", "c", "d"])
    assert _titles(conversation) == ["d", "c", "b", "a"]

    conversation.set_thread_pinned(b, True)
    conversation.set_thread_pinned(a, True)
    # The newest pin leads the pinned section; the rest keep creation order.
    assert _titles(conversation) == ["a", "b", "d", "c"]

    conversation.reorder_thread(c, above_id=None, below_id=d)
    assert _titles(conversation) == ["a", "b", "c", "d"]
    conversation.reorder_thread(a, above_id=b, below_id=None)
    assert _titles(conversation) == ["b", "a", "c", "d"]

    conversation.set_thread_pinned(a, False)
    # Unpinning returns the conversation to its place by creation time.
    assert _titles(conversation) == ["b", "c", "d", "a"]


def test_repeated_drags_into_one_gap_respace_the_section(storage) -> None:
    conversation = LLMConversationService(session_factory=storage.session_factory)
    a, b, c = _seed(storage, ["a", "b", "c"])
    adjacent = math.nextafter(1.0, 2.0)
    with storage.session_factory() as session:
        for key, rank in ((a, 1.0), (b, adjacent), (c, 0.0)):
            session.get(ConversationThreadRow, key).display_rank = rank
        session.commit()
    assert rank_between(adjacent, 1.0) is None
    conversation.reorder_thread(c, above_id=b, below_id=a)
    assert _titles(conversation) == ["b", "c", "a"]


def test_project_threads_keep_their_project_when_reordered(storage) -> None:
    with storage.session_factory() as session:
        project = ProjectRow(name="Retail", is_workspace=True)
        session.add(project)
        session.commit()
        project_id = project.id
    conversation = LLMConversationService(session_factory=storage.session_factory)
    first, second = _seed(storage, ["first", "second"], project_id=project_id)
    conversation.reorder_thread(second, above_id=first, below_id=None)
    rows = arrange(conversation.list_threads())
    assert [row.title for row in rows] == ["first", "second"]
    assert {row.project_id for row in rows} == {project_id}


def test_new_activity_does_not_move_a_thread(storage) -> None:
    conversation = LLMConversationService(session_factory=storage.session_factory)
    a, _b = _seed(storage, ["a", "b"])
    conversation.rename_thread(a, "renamed")
    assert _titles(conversation) == ["b", "renamed"]


def test_turn_outcomes_persist_marks_without_moving_or_reading_threads(storage) -> None:
    conversation = LLMConversationService(session_factory=storage.session_factory)
    a, = _seed(storage, ["a"])

    def marks() -> tuple[bool, bool]:
        row = LLMConversationService(session_factory=storage.session_factory).list_threads()[0]
        return row.unread, row.last_turn_failed

    assert marks() == (False, False)
    conversation.record_turn_outcome(a, failed=True, unread=True)
    assert marks() == (True, True)
    # A later success clears the failure; only opening clears unread.
    conversation.record_turn_outcome(a, failed=False, unread=False)
    assert marks() == (True, False)
    conversation.mark_thread_read(a)
    assert marks() == (False, False)
    conversation.record_turn_outcome(a + 1, failed=True, unread=True)
    conversation.mark_thread_read(a + 1)
