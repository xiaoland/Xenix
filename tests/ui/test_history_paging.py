"""A long conversation opens at its latest turns and brings back earlier ones while scrolling."""

from __future__ import annotations

from PySide6.QtWidgets import QTextBrowser
import pytest

from xenix.services.agent.chatbot_events import ChatbotEvent
from xenix.ui.conversation.timeline import ChatTimeline

TURNS = 60


def conversation(turns: int = TURNS) -> list[ChatbotEvent]:
    events = []
    for turn in range(turns):
        for author, text in (("user", f"问题 {turn}"), ("assistant", f"回答 {turn}\n\n" + "说明文字。" * 40)):
            number = len(events) + 1
            events.append(ChatbotEvent(
                id=f"m{number}", kind="text", author=author, text=text, source_message_ids=[number],
                content_blocks=[{"type": "text", "text": text}],
            ))
    return events


@pytest.fixture
def timeline(qtbot):
    view = ChatTimeline()
    qtbot.addWidget(view)
    view.resize(760, 600)
    view.show()
    return view


def shown(view: ChatTimeline) -> list[int]:
    layout = view._message_layout
    bubbles = {bubble: key for key, bubble in view.message_bubbles_by_id.items()}
    return [bubbles[layout.itemAt(index).widget()] for index in range(layout.count() - 1)]


def settled(qtbot, view: ChatTimeline) -> None:
    def layout_ready() -> None:
        assert not view._earlier_timer.isActive() and not view._hold_timer.isActive()
        for bubble in view.message_bubbles_by_id.values():
            if bubble.is_user_message:
                continue
            body = bubble.findChild(QTextBrowser)
            assert body is not None and body.isVisible()
            assert bubble.height() >= body.minimumHeight() > 0

    qtbot.waitUntil(layout_ready, timeout=10_000)


def test_plain_messages_keep_their_height_and_scroll(qtbot, timeline):
    timeline.render_events(conversation(6))
    settled(qtbot, timeline)
    bubble = timeline.message_bubbles_by_id[12]
    assert bubble.height() >= bubble.findChild(QTextBrowser).minimumHeight() > 0
    assert timeline._scroll.verticalScrollBar().maximum() > 0


def test_opening_builds_only_the_latest_turns(qtbot, timeline):
    timeline.render_events(conversation())
    settled(qtbot, timeline)
    ids = shown(timeline)
    assert len(ids) < TURNS
    assert ids == list(range(ids[0], 2 * TURNS + 1)) and ids[0] % 2 == 1
    bar = timeline._scroll.verticalScrollBar()
    assert bar.value() == bar.maximum() > 0
    assert list(timeline.message_bubbles_by_id) == ids


def test_scrolling_up_adds_turns_without_moving_the_text(qtbot, timeline):
    timeline.render_events(conversation())
    settled(qtbot, timeline)
    before = shown(timeline)
    bar = timeline._scroll.verticalScrollBar()
    bar.setValue(bar.pageStep() // 2)
    reading = timeline.message_bubbles_by_id[before[2]]
    place = reading.mapTo(timeline, reading.rect().topLeft()).y()
    settled(qtbot, timeline)
    after = shown(timeline)
    assert after[0] < before[0] and after == list(range(after[0], 2 * TURNS + 1))
    assert reading.mapTo(timeline, reading.rect().topLeft()).y() == place
    assert bar.value() >= 2 * bar.pageStep()


def test_scrolling_reaches_the_first_message(qtbot, timeline):
    timeline.render_events(conversation())
    bar = timeline._scroll.verticalScrollBar()

    def at_start():
        bar.setValue(0)
        return 1 in timeline.message_bubbles_by_id and bar.value() == 0

    qtbot.waitUntil(at_start, timeout=20000)
    settled(qtbot, timeline)
    assert shown(timeline) == list(range(1, 2 * TURNS + 1))
    assert "回答 0" in timeline.message_bubbles_by_id[2].findChild(QTextBrowser).toPlainText()


def test_a_new_message_keeps_the_turns_already_brought_back(qtbot, timeline):
    events = conversation()
    timeline.render_events(events)
    settled(qtbot, timeline)
    timeline._scroll.verticalScrollBar().setValue(0)
    settled(qtbot, timeline)
    first = shown(timeline)[0]
    longer = conversation(TURNS + 1)
    timeline.render_events(longer)
    settled(qtbot, timeline)
    assert shown(timeline) == list(range(first, len(longer) + 1))


def test_another_conversation_starts_from_its_own_end(qtbot, timeline):
    timeline.render_events(conversation())
    timeline.clear_messages()
    timeline.render_events(conversation(2))
    settled(qtbot, timeline)
    assert shown(timeline) == [1, 2, 3, 4]


def test_a_long_turn_is_never_cut(qtbot, timeline):
    events = conversation(3)
    events[3:3] = [
        ChatbotEvent(id=f"n{index}", kind="text", author="assistant", text=f"步骤 {index}", source_message_ids=[100 + index],
                     content_blocks=[{"type": "text", "text": f"步骤 {index}"}])
        for index in range(30)
    ]
    timeline.render_events(events)
    assert shown(timeline)[0] in (1, 3)
