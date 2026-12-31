"""A long conversation opens at its latest turns and brings back earlier ones while scrolling."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QPointF
from PySide6.QtGui import QEnterEvent
from PySide6.QtWidgets import QApplication, QTextBrowser
import pytest

from tests.ui.scenario_adapter import capture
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


def test_outline_and_jump_switch_between_history_and_the_end_of_the_last_question(qtbot, timeline):
    events = conversation(16)
    events[-1].content_blocks[0]["text"] = "长回复分段。\n\n" * 60
    timeline.render_events(events)
    settled(qtbot, timeline)
    assert 1 not in timeline.message_bubbles_by_id
    nav = timeline._navigation
    nav.outline.click()
    menu = nav.popup
    assert menu.isVisible() and menu.count() == 16 and menu.currentRow() == 15
    menu.itemClicked.emit(menu.item(0))
    qtbot.waitUntil(lambda: 1 in timeline.message_bubbles_by_id)
    settled(qtbot, timeline)
    bar = timeline._scroll.verticalScrollBar()
    assert abs(timeline.message_bubbles_by_id[1].y() - bar.value()) < 24
    assert nav.jump.accessibleName() == nav.tr("Scroll to bottom")
    nav.jump.click()
    qtbot.waitUntil(lambda: bar.value() == bar.maximum())
    assert nav.jump.accessibleName() == nav.tr("Previous message end")
    nav.jump.click()
    assert abs(timeline.message_bubbles_by_id[31].geometry().bottom() - bar.value()) < 24
    bar.setValue(bar.maximum() - 1)
    assert nav.jump.accessibleName() == nav.tr("Scroll to bottom")
    timeline.clear_messages()
    assert not nav.isVisible()


@pytest.mark.ui_capture
def test_running_jump_animates_and_returns_to_latest_even_after_scrolling(qtbot, timeline):
    timeline.render_events(conversation(3))
    settled(qtbot, timeline)
    nav = timeline._navigation
    bar = timeline._scroll.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    down = nav.jump.icon().cacheKey()
    timeline.set_running(True)
    QApplication.sendEvent(nav.jump, QEvent(QEvent.Type.Leave))
    before = nav.jump.grab().toImage()
    qtbot.waitUntil(lambda: nav.jump.grab().toImage() != before)
    capture(nav, "conversation-running")
    QApplication.sendEvent(nav.outline, QEnterEvent(QPointF(), QPointF(), QPointF()))
    capture(nav, "conversation-outline-hover")
    QApplication.sendEvent(nav.outline, QEvent(QEvent.Type.Leave))
    QApplication.sendEvent(nav.jump, QEnterEvent(QPointF(), QPointF(), QPointF()))
    capture(nav, "conversation-jump-hover")
    assert nav.jump.icon().cacheKey() == down
    nav.jump.click()
    qtbot.waitUntil(lambda: bar.value() == bar.maximum())
    nav.jump.click()
    assert bar.value() == bar.maximum()
    assert nav.jump.accessibleName() == nav.tr("Scroll to bottom")
    QApplication.sendEvent(nav.jump, QEvent(QEvent.Type.Leave))
    assert nav.jump.icon().cacheKey() != down
    timeline.set_running(False)
    assert nav.jump.accessibleName() == nav.tr("Previous message end")


def test_final_snapshot_respects_reading_position_until_user_jumps_back(qtbot, timeline):
    events = conversation(5)
    timeline.render_events(events)
    settled(qtbot, timeline)
    timeline.set_running(True)
    bar = timeline._scroll.verticalScrollBar()
    position = bar.maximum() // 2
    bar.setValue(position)
    events[-1].content_blocks[0]["text"] += "新的分析结果。\n" * 40
    timeline.render_events(events)
    timeline.set_running(False)
    settled(qtbot, timeline)
    assert bar.value() == position < bar.maximum()
    timeline._navigation.jump.click()
    qtbot.waitUntil(lambda: bar.value() == bar.maximum())


def test_fold_keeps_live_results_and_failures_accessible(qtbot, timeline):
    from xenix.ui.conversation.work_process import WorkProcess

    def step(key, status):
        return ChatbotEvent(id=key, author="tool", kind="tool", status=status, summary="Query",
                            detail_blocks=[{"type": "text", "text": "16 rows"}])

    timeline.render_events([step("a", "completed"), step("b", "in_progress")])
    group = timeline.findChild(WorkProcess)
    first, second = group.steps
    assert not second.isHidden()
    timeline.apply_chatbot_event(step("b", "completed"))
    assert first.isHidden() and second.isHidden()
    group._toggle.click()
    first._chevron_button.click()
    assert not first._detail_browser.isHidden()
    group._toggle.click()
    group._toggle.click()
    assert not first._detail_browser.isHidden()
    timeline.render_events([step("a", "completed"), step("b", "completed")])
    restored = timeline._event_widgets_by_id["a"]
    assert restored.isVisible() and restored._detail_browser.isVisible()
    timeline.render_events([step("g", "completed"), step("h", "in_progress")])
    timeline._event_widgets_by_id["h"]._chevron_button.click()
    timeline.render_events([step("g", "completed"), step("h", "completed")])
    assert timeline._event_widgets_by_id["h"]._detail_browser.isVisible()
    timeline.render_events([step("c", "failed"), step("d", "completed")])
    assert not timeline._event_widgets_by_id["c"].isHidden()
    timeline.render_events([step("e", "completed"), step("f", "cancelled")])
    group = timeline._event_widgets_by_id["f"].parentWidget()
    assert group._toggle.text() == group.tr("Work process cancelled")
    assert not group.steps[-1].isHidden()
