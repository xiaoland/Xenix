"""Each request tells the model today's date, and nothing finer, so the prompt cache survives the day."""

from __future__ import annotations

from datetime import date

from xenix.services.llm.conversation_messages import build_provider_messages
from xenix.services.llm.conversation_models import ConversationSnapshot
from xenix.services.llm.tool_registry import AgentToolRegistry
from xenix.services.storage.models import ConversationThreadRow


def test_system_prompt_ends_with_todays_date_only() -> None:
    snapshot = ConversationSnapshot(thread=ConversationThreadRow(id=1, title="t", system_prompt="BASE"))
    registry = AgentToolRegistry()
    days = iter([date(2026, 12, 24), date(2026, 12, 25)])
    first, second = (
        build_provider_messages(snapshot, tool_registry=registry, today=lambda: next(days))[0].content
        for _ in range(2)
    )
    assert first == "BASE\n\nToday is Thursday, 2026-12-24 (the user's local date)."
    assert second.endswith("Friday, 2026-12-25 (the user's local date).")
