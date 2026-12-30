"""Chat timeline: message/event entry maintenance, scrolling, and display.

``ChatTimeline`` owns the message column, the scroll area, the scroll-to-bottom
button, and the per-event widget registry.  It renders canonical Chatbot events
and re-emits link activations; it never reaches into the composer.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from types import SimpleNamespace

from PySide6.QtCore import QEvent, QPropertyAnimation, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QHideEvent, QPalette, QShowEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from ...services import answer_ui
from ...services.agent import (
    ChatbotEvent,
    ChatbotEventAuthor,
    ChatbotEventKind,
    ChatbotEventStatus,
    project_chatbot_events,
)
from ..design import apply_theme, style_button
from ..icons import scroll_to_bottom_icon
from .. import motion
from ..motion import reveal, tween
from ..semantic_identity import identify
from .answer_panel import AnswerPanel
from .navigation import ConversationNavigation
from .work_process import WorkProcess
from .presentation import ArtifactResolver, ChatbotBlock, coerce_blocks, event_display_blocks
from .widgets import ChatMessageBubble, ConnectionRetryItem, ToolCallItem, UsageOverviewItem

_SCROLL_FOLLOW_THRESHOLD = 24


# A conversation opens with its latest turns; earlier ones are built as the reader gets near them.
_OPENING_EVENTS = 12
_PAGES_AHEAD = 2


def _is_request(event: ChatbotEvent) -> bool:
    return event.kind is ChatbotEventKind.TEXT and event.author is ChatbotEventAuthor.USER


def _turn_start(events: Sequence[ChatbotEvent], index: int) -> int:
    """The request that opened the turn at `index`: a turn is always shown whole."""
    while index > 0 and not _is_request(events[index]):
        index -= 1
    return index


class _MessageContainer(QWidget):
    """The scrolled message column, sized by height-for-width alone.

    Wrapping labels report a two-line minimum measured at a narrow width; summed over a
    long conversation that overstates the column and leaves blank space under the last
    message. The scroll area already sizes the column by its height for the viewport width.
    """

    def minimumSizeHint(self) -> QSize:
        # Without a wrapping label there is no height-for-width, and the plain sum is exact.
        if not self.layout().hasHeightForWidth():
            return super().minimumSizeHint()
        # Keep minimums set on purpose; drop only the ones summed from wrapped labels.
        explicit = max(
            (child.minimumHeight() for child in self.findChildren(
                QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly)),
            default=0,
        )
        return QSize(super().minimumSizeHint().width(), explicit)

class ChatTimeline(QWidget):
    draft_requested = Signal(str)
    reply_requested = Signal(str, bool)
    service_link_activated = Signal(str)
    source_file_activated = Signal(str)
    message_edit_requested = Signal(object)
    message_copy_requested = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.usage_tooltip: Callable[[str, QLabel], None] | None = None
        self._thinking_bubble: ChatMessageBubble | None = None
        self._event_widgets_by_id: dict[int | str, QWidget] = {}
        self._message_bubbles_by_id: dict[int | str, ChatMessageBubble] = {}
        self._answers: dict[str, AnswerPanel] = {}
        self._answer_events: dict[str, ChatbotEvent] = {}
        self._earlier: list[ChatbotEvent] = []
        self._requests: dict[str, ChatbotEvent] = {}
        self._destination: str | None = None
        self._insert_at: int | None = None
        self._distance_from_end: int | None = None
        self._artifact_resolver: ArtifactResolver | None = None
        self._auto_follow_latest = True
        self._scroll_to_latest_token = 0
        self._scrollbar_adjusting = False

        self._message_container = _MessageContainer()
        self._message_container.setObjectName("chatMessageContainer")
        apply_theme(self._message_container)
        self._message_outer_layout = QHBoxLayout(self._message_container)
        self._message_outer_layout.setObjectName("chatMessageOuterLayout")
        self._message_outer_layout.setContentsMargins(0, 0, 0, 0)
        self._message_outer_layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self._message_outer_layout.setSpacing(0)

        self._message_column = QWidget()
        self._message_column.setObjectName("chatMessageColumn")
        self._message_layout = QVBoxLayout(self._message_column)
        self._message_layout.setObjectName("chatMessageLayout")
        self._message_layout.setContentsMargins(0, 20, 0, 20)
        self._message_layout.setSpacing(12)
        self._message_layout.addStretch(1)

        self._message_outer_layout.addWidget(self._message_column, 1)

        self._scroll = QScrollArea()
        self._scroll.setObjectName("chatScrollArea")
        self._scroll.setWidgetResizable(True)
        self._scroll.setWidget(self._message_container)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.viewport().setBackgroundRole(QPalette.ColorRole.Window)
        apply_theme(self._scroll.viewport())
        scrollbar = self._scroll.verticalScrollBar()
        self._jump = QPropertyAnimation(scrollbar, b"value", self)
        self._jump.finished.connect(self._finish_jump)
        scrollbar.actionTriggered.connect(self._jump.stop)
        scrollbar.sliderPressed.connect(self._jump.stop)
        scrollbar.valueChanged.connect(self._handle_scroll_value_changed)
        scrollbar.rangeChanged.connect(self._handle_scroll_range_changed)
        # One turn at a time, with room in between for scrolling and painting.
        self._earlier_timer = QTimer(self, singleShot=True, interval=30)
        self._earlier_timer.timeout.connect(self._load_earlier_turn)
        self._hold_timer = QTimer(self, singleShot=True, interval=300)
        self._hold_timer.timeout.connect(self._release_position)
        scrollbar.sliderReleased.connect(self._want_earlier)

        self._scroll_to_bottom_button = QToolButton(self)
        self._scroll_to_bottom_button.setObjectName("scrollToBottomButton")
        self._scroll_to_bottom_button.setFixedSize(36, 36)
        self._scroll_to_bottom_button.setIcon(scroll_to_bottom_icon())
        self._scroll_to_bottom_button.setIconSize(QSize(18, 18))
        self._scroll_to_bottom_button.setAutoRaise(True)
        style_button(self._scroll_to_bottom_button, compact=True)
        self._scroll_to_bottom_button.clicked.connect(self._handle_scroll_to_bottom_clicked)
        self._scroll_to_bottom_button.hide()
        identify(self._scroll_to_bottom_button, "chat.timeline.scroll-to-bottom")

        self._navigation = ConversationNavigation(self)
        self._navigation.requested.connect(self._show_outline)
        self._navigation.selected.connect(self._go_to_question)
        self._navigation.reply.connect(self._go_to_reply)
        self._jump_timer = QTimer(self, singleShot=True)
        self._jump_timer.timeout.connect(self._reveal_destination)

        root = QVBoxLayout(self)
        root.setObjectName("chatTimelineRootLayout")
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._scroll, 1)

        self.retranslate_ui()
        self._sync_scroll_to_bottom_button_geometry()
        self._sync_scroll_to_bottom_button_visibility()

    def retranslate_ui(self) -> None:
        self._navigation.retranslate_ui()
        self._scroll_to_bottom_button.setToolTip(self.tr("Scroll to bottom"))
        self._scroll_to_bottom_button.setAccessibleName(self.tr("Scroll to bottom"))
        for index in range(self._message_layout.count()):
            item = self._message_layout.itemAt(index)
            widget = item.widget() if item is not None else None
            retranslate = getattr(widget, "retranslate_ui", None)
            if callable(retranslate):
                retranslate()

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)

    def set_artifact_resolver(self, resolver: ArtifactResolver | None) -> None:
        self._artifact_resolver = resolver

    @property
    def scroll_to_bottom_button(self) -> QToolButton:
        return self._scroll_to_bottom_button

    @property
    def message_bubbles_by_id(self) -> dict[int | str, ChatMessageBubble]:
        return self._message_bubbles_by_id

    def render_events(self, events: list[ChatbotEvent]) -> None:
        self.hide_thinking_indicator()
        # Whatever the reader already scrolled back to stays available.
        start = _turn_start(events, max(0, len(events) - _OPENING_EVENTS))
        shown = next((index for index, event in enumerate(events) if event.id in self._event_widgets_by_id), start)
        start = min(start, shown)
        self._earlier, events = list(events[:start]), events[start:]
        retained = {event.id: event.interactive_answer for event in events if event.interactive_answer}
        for key, panel in list(self._answers.items()):
            if retained.get(key) != panel.answer:
                self._answers.pop(key).stop()
        # An unchanged answer stays on screen as it is, with whatever is open or typed in it.
        kept: dict[str, ChatMessageBubble] = {}
        for event in events:
            bubble = self._event_widgets_by_id.get(event.id)
            if event.id in self._answers and self._answer_events.get(event.id) == event and isinstance(bubble, ChatMessageBubble):
                bubble.clear_footer_note()
                kept[event.id] = bubble
        self._clear_widgets(keep=list(kept.values()))
        for event in events:
            if (bubble := kept.get(event.id)) is None:
                self.add_event(event, auto_scroll=False)
                continue
            if event.source_message_ids:
                self._message_bubbles_by_id[event.source_message_ids[0]] = bubble
            self._insert_item(bubble, event.id, False)
        self._auto_follow_latest = True
        self._scroll_to_latest(force=True)

    def reveal_submission(self) -> None:
        # One acknowledgement, even when the harness replaces the complete timeline.
        bubble = next((item for item in reversed(self._message_bubbles_by_id.values()) if item.is_user_message), None)
        if bubble is not None:
            QTimer.singleShot(0, bubble, lambda: reveal(bubble))

    def refresh_answer_preference(self) -> None:
        enabled = answer_ui.enabled()
        for event_id, panel in self._answers.items():
            if enabled:
                panel.start()
            else:
                panel.stop()
            panel.setVisible(enabled or not panel.answer.prose)
            bubble = self._event_widgets_by_id.get(event_id)
            if isinstance(bubble, ChatMessageBubble):
                bubble.show_static_text(not panel.live)

    def clear_messages(self) -> None:
        self._answers.clear()
        self._answer_events.clear()
        self._earlier = []
        self._clear_widgets()

    def _clear_widgets(self, keep: Sequence[QWidget] = ()) -> None:
        self._jump.stop()
        self._earlier_timer.stop()
        self._jump_timer.stop()
        self._destination = None
        self._requests.clear()
        self._navigation.popup.hide()
        self._navigation.hide()
        self._release_position()
        self._thinking_bubble = None
        self._event_widgets_by_id.clear()
        self._message_bubbles_by_id.clear()
        while self._message_layout.count() > 1:
            item = self._message_layout.takeAt(0)
            widget = item.widget()
            if widget is not None and widget not in keep:
                self._discard(widget)

    def _want_earlier(self) -> None:
        if self._earlier and not self._earlier_timer.isActive():
            self._earlier_timer.start()

    def _load_earlier_turn(self) -> None:
        """Put the turn before the first shown one on top, without moving what is being read."""
        bar = self._scroll.verticalScrollBar()
        if not self._earlier or not self.isVisible() or bar.isSliderDown() or (not self._destination and bar.value() >= _PAGES_AHEAD * bar.pageStep()):
            return
        start = _turn_start(self._earlier, len(self._earlier) - 1)
        turn, self._earlier = self._earlier[start:], self._earlier[:start]
        if not self._auto_follow_latest:
            self._distance_from_end = bar.maximum() - bar.value()
            self._hold_timer.start()
        # Both lookups stay in conversation order.
        widgets, bubbles = dict(self._event_widgets_by_id), dict(self._message_bubbles_by_id)
        self._event_widgets_by_id.clear()
        self._message_bubbles_by_id.clear()
        self._insert_at = 0
        try:
            for event in turn:
                self.add_event(event, auto_scroll=False)
        finally:
            self._insert_at = None
            self._event_widgets_by_id.update(widgets)
            self._message_bubbles_by_id.update(bubbles)
        if self._destination:
            self._jump_timer.start()
        else:
            self._want_earlier()

    def _release_position(self) -> None:
        self._hold_timer.stop()
        self._distance_from_end = None

    def add_message(
        self,
        author: str,
        blocks: list[ChatbotBlock],
        *,
        message_id: int | str | None = None,
        event_id: str | None = None,
        auto_scroll: bool = True,
        actions: bool = False,
    ) -> ChatMessageBubble:
        bubble = ChatMessageBubble(
            author=author,
            blocks=blocks,
            artifact_resolver=self._artifact_resolver,
            parent=self,
            actions=actions,
        )
        bubble.link_activated.connect(self.service_link_activated.emit)
        bubble.source_file_activated.connect(self.source_file_activated.emit)
        if actions and message_id is not None:
            bubble.edit_requested.connect(lambda: self.message_edit_requested.emit(message_id))
            bubble.copy_requested.connect(lambda: self.message_copy_requested.emit(message_id))
        if message_id is not None:
            self._message_bubbles_by_id[message_id] = bubble
        self._insert_item(bubble, event_id or message_id, auto_scroll)
        return bubble

    def _current_request(self) -> str:
        bar = self._scroll.verticalScrollBar()
        keys = [key for key in self._event_widgets_by_id if key in self._requests]
        if self._is_scroll_at_bottom():
            return keys[-1]
        return next((key for key in reversed(keys) if self._event_widgets_by_id[key].y() <= bar.value() + 32), keys[0])

    def _show_outline(self) -> None:
        requests = [event for event in self._earlier if _is_request(event)]
        requests.extend(self._requests[key] for key in self._event_widgets_by_id if key in self._requests)
        rows = []
        for event in requests:
            blocks = event_display_blocks(event)
            text = " ".join(block.text for block in blocks).strip() or " ".join(block.file_name for block in blocks)
            if text.strip():
                rows.append((event.id, " ".join(text.split()), event.created_at))
        if rows:
            self._navigation.show_outline(rows, self._current_request())

    def _go_to_question(self, key: str) -> None:
        self._destination = key
        self._jump.stop()
        self._cancel_pending_scroll_to_latest()
        self._auto_follow_latest = False
        self._reveal_destination()

    def _reveal_destination(self) -> None:
        key = self._destination
        if key is None:
            return
        if key not in self._event_widgets_by_id and self._earlier:
            self._want_earlier()
            return
        self._destination = None
        self._release_position()
        if widget := self._event_widgets_by_id.get(key):
            self._scroll.verticalScrollBar().setValue(widget.y() - 12)

    def _go_to_reply(self) -> None:
        question = self._event_widgets_by_id[self._current_request()]
        index = self._message_layout.indexOf(question)
        reply = self._message_layout.itemAt(index + 1).widget()
        if reply is not None:
            self._cancel_pending_scroll_to_latest()
            self._scroll.verticalScrollBar().setValue(reply.y() - 12)

    def _insert_item(
        self,
        widget: ChatMessageBubble | ToolCallItem | ConnectionRetryItem | UsageOverviewItem,
        event_id: int | str | None,
        auto_scroll: bool,
    ) -> None:
        """Keep layout order and event lookup in sync before following a new entry."""
        widget.set_available_width(self._message_column.width())
        self._insert_row(widget)
        if event_id is not None:
            self._event_widgets_by_id[event_id] = widget
        if auto_scroll:
            self._scroll_to_latest()

    def _insert_row(self, widget: QWidget) -> None:
        self._message_layout.insertWidget(self._message_insert_index(), widget)
        if self._insert_at is not None:
            self._insert_at += 1

    def add_user_message(self, blocks: list[ChatbotBlock], *, auto_scroll: bool = True) -> None:
        self.add_message("You", blocks, auto_scroll=auto_scroll)

    def show_error(self, message: str) -> None:
        self.add_message("System", [ChatbotBlock(type="ui_error", message=message)])

    def add_event(self, event: ChatbotEvent, *, auto_scroll: bool = True) -> QWidget | None:
        if event.kind in {ChatbotEventKind.ACTIVITY, ChatbotEventKind.THINKING}:
            return self._add_activity_indicator(event, auto_scroll=auto_scroll)
        if event.kind is ChatbotEventKind.TOOL:
            tool = ToolCallItem(event, artifact_resolver=self._artifact_resolver, parent=self)
            tool.link_activated.connect(self.service_link_activated.emit)
            if event.icon_key == "history":
                self._insert_item(tool, event.id, auto_scroll)
                return tool
            before = self._message_layout.itemAt(self._message_insert_index() - 1)
            group = before.widget() if before is not None else None
            if not isinstance(group, WorkProcess):
                group = WorkProcess(self)
                self._insert_row(group)
            group.append(tool)
            self._event_widgets_by_id[event.id] = tool
            if auto_scroll:
                self._scroll_to_latest()
            return tool
        if event.kind is ChatbotEventKind.USAGE:
            usage = UsageOverviewItem(event, parent=self, tooltip=self.usage_tooltip)
            if self._attach_to_answer(usage):
                if event.id is not None:
                    self._event_widgets_by_id[event.id] = usage
                if auto_scroll:
                    self._scroll_to_latest()
                return usage
            self._insert_item(usage, event.id, auto_scroll)
            return usage
        if event.kind is ChatbotEventKind.CONNECTION:
            item = ConnectionRetryItem(event, parent=self)
            self._insert_item(item, event.id, auto_scroll)
            return item
        blocks = event_display_blocks(event)
        if event.kind is ChatbotEventKind.TEXT and not blocks:
            # A reasoning-only Assistant Message and a user event containing
            # only UI-hidden attachment blocks remain in the Event stream but
            # must not allocate an empty visual card.
            return None
        bubble = self.add_message(
            self._event_author_label(event.author),
            blocks,
            message_id=event.source_message_ids[0] if event.source_message_ids else None,
            event_id=event.id,
            auto_scroll=auto_scroll,
            actions=event.kind is ChatbotEventKind.TEXT and bool(event.source_message_ids),
        )
        if _is_request(event):
            self._requests[event.id] = event
            self._navigation.show()
            self._navigation.raise_()
        self._attach_answer(event, bubble)
        return bubble

    def _attach_answer(self, event: ChatbotEvent, bubble: ChatMessageBubble) -> None:
        answer = event.interactive_answer
        panel = self._answers.get(event.id)
        if panel is not None and panel.answer != answer:
            self._answers.pop(event.id).stop()
            panel.hide()
            panel.deleteLater()
            panel = None
            bubble.show_static_text(True)
        if answer is None or (answer.disabled and answer.prose):
            return
        self._answer_events[event.id] = event
        created = panel is None
        if panel is None:
            panel = AnswerPanel(answer, bubble, markdown=bubble.markdown_view)
            self._answers[event.id] = panel
            panel.draft_requested.connect(self.draft_requested.emit)
            panel.reply_requested.connect(self.reply_requested.emit)
        bubble.attach_answer(panel)
        if not created:
            panel.rehost(bubble.markdown_view)
        bubble.show_static_text(not panel.live)

    def _activity_blocks(self, event: ChatbotEvent) -> list[ChatbotBlock]:
        if event.content_blocks:
            return coerce_blocks(event.content_blocks)
        return [ChatbotBlock(type="thinking", text="Thinking...")]

    def _add_activity_indicator(self, event: ChatbotEvent, *, auto_scroll: bool = True) -> ChatMessageBubble:
        bubble = self.add_message(
            self._event_author_label(event.author),
            self._activity_blocks(event),
            event_id=event.id,
            auto_scroll=False,
        )
        self._thinking_bubble = bubble
        bubble.set_answer_progress(event.summary == "interactive_answer")
        if auto_scroll:
            self._scroll_to_latest()
        return bubble

    def apply_message_event(self, message, *, auto_scroll: bool = True) -> None:
        """Compatibility entry point that still follows the Event projection."""

        for event in project_chatbot_events(SimpleNamespace(messages=[message])):
            self.apply_chatbot_event(event, auto_scroll=auto_scroll)

    def apply_chatbot_event(self, event: ChatbotEvent, *, auto_scroll: bool = True) -> None:
        if event.kind in {ChatbotEventKind.ACTIVITY, ChatbotEventKind.THINKING}:
            self._apply_activity_event(event, auto_scroll=auto_scroll)
            return
        if event.kind is ChatbotEventKind.CONNECTION and event.status is ChatbotEventStatus.COMPLETED:
            self._remove_event_widget(event.id)
            return
        self.hide_thinking_indicator()
        self._apply_committed_event(event, auto_scroll=auto_scroll)

    def _apply_committed_event(self, event: ChatbotEvent, *, auto_scroll: bool) -> None:
        display_blocks = event_display_blocks(event)
        if event.kind is ChatbotEventKind.TEXT and not display_blocks:
            self._remove_event_widget(event.id)
            for source_id in event.source_message_ids:
                if source_id != event.id:
                    self._remove_event_widget(source_id)
            return
        existing = self._event_widgets_by_id.get(event.id)
        waiting = next((index for index, item in enumerate(self._earlier) if item.id == event.id), None)
        if waiting is not None:
            self._earlier[waiting] = event
            return
        if existing is None:
            self.add_event(event, auto_scroll=auto_scroll)
            return
        if isinstance(existing, (ToolCallItem, ConnectionRetryItem, UsageOverviewItem)):
            existing.set_event(event)
            if isinstance(group := existing.parentWidget(), WorkProcess):
                group.refresh()
        elif isinstance(existing, ChatMessageBubble):
            if _is_request(event):
                self._requests[event.id] = event
            existing.set_blocks(display_blocks)
            self._attach_answer(event, existing)
        if auto_scroll:
            self._scroll_to_latest()

    def _apply_activity_event(self, event: ChatbotEvent, *, auto_scroll: bool) -> None:
        if event.status is not ChatbotEventStatus.IN_PROGRESS:
            self._remove_event_widget(event.id)
            return
        if event.summary in {"answer_preview", "answer_preview_document"}:
            self._apply_preview(event, auto_scroll=auto_scroll)
            return
        if event.kind is ChatbotEventKind.ACTIVITY:
            bubble = self._thinking_bubble
            if bubble is None:
                self._add_activity_indicator(event, auto_scroll=auto_scroll)
                return
            for event_id, widget in list(self._event_widgets_by_id.items()):
                if widget is bubble:
                    self._event_widgets_by_id.pop(event_id, None)
            self._event_widgets_by_id[event.id] = bubble
        else:
            bubble = self._event_widgets_by_id.get(event.id)
            if not isinstance(bubble, ChatMessageBubble):
                self._add_activity_indicator(event, auto_scroll=auto_scroll)
                return
            self._thinking_bubble = bubble
        if not bubble.has_preview:
            bubble.set_blocks(self._activity_blocks(event))
            bubble.set_answer_progress(event.summary == "interactive_answer")
        if auto_scroll:
            self._scroll_to_latest()

    def _apply_preview(self, event: ChatbotEvent, *, auto_scroll: bool) -> None:
        """The reply as it is being written; an empty preview withdraws a failed attempt's text."""
        bubble = self._thinking_bubble
        if bubble is None:
            bubble = self._add_activity_indicator(event, auto_scroll=False)
        for event_id, widget in list(self._event_widgets_by_id.items()):
            if widget is bubble:
                self._event_widgets_by_id.pop(event_id, None)
        self._event_widgets_by_id[event.id] = bubble
        if event.text:
            bubble.show_preview(event.text, document=event.summary == "answer_preview_document")
        else:
            bubble.clear_preview()
            bubble.set_blocks(self._activity_blocks(event))
        if auto_scroll:
            self._scroll_to_latest()

    def _discard(self, widget: QWidget) -> None:
        if isinstance(widget, ChatMessageBubble):
            widget.clear_preview()
        widget.hide()
        widget.deleteLater()

    def _remove_event_widget(self, event_id: str) -> None:
        panel = self._answers.pop(event_id, None)
        if panel is not None:
            panel.stop()
        widget = self._event_widgets_by_id.pop(event_id, None)
        if widget is None:
            widget = self._message_bubbles_by_id.get(event_id)
        if widget is None:
            return
        for mapped_id, mapped_widget in list(self._event_widgets_by_id.items()):
            if mapped_widget is widget or widget.isAncestorOf(mapped_widget):
                self._event_widgets_by_id.pop(mapped_id, None)
        for mapped_id, mapped_widget in list(self._message_bubbles_by_id.items()):
            if mapped_widget is widget:
                self._message_bubbles_by_id.pop(mapped_id, None)
        if widget is self._thinking_bubble:
            self._thinking_bubble = None
        if self._requests.pop(event_id, None):
            self._navigation.popup.hide()
            self._navigation.setVisible(bool(self._requests))
        if isinstance(widget, ToolCallItem) and isinstance(group := widget.parentWidget(), WorkProcess):
            group.remove(widget)
            self._discard(widget)
            if group.steps:
                return
            widget = group
        self._message_layout.removeWidget(widget)
        self._discard(widget)

    def hide_thinking_indicator(self) -> None:
        if self._thinking_bubble is None:
            return
        bubble = self._thinking_bubble
        self._thinking_bubble = None
        for event_id, widget in list(self._event_widgets_by_id.items()):
            if widget is bubble:
                self._event_widgets_by_id.pop(event_id, None)
        self._message_layout.removeWidget(bubble)
        self._discard(bubble)

    def _attach_to_answer(self, usage: UsageOverviewItem) -> bool:
        """Put a turn's usage on the row of the answer it follows, beside the copy action."""
        item = self._message_layout.itemAt(self._message_insert_index() - 1)
        answer = item.widget() if item is not None else None
        if not isinstance(answer, ChatMessageBubble) or answer.is_user_message:
            return False
        usage.set_inline()
        return answer.attach_footer_note(usage)

    def _message_insert_index(self) -> int:
        if self._insert_at is not None:
            return self._insert_at
        if self._thinking_bubble is None:
            return self._message_layout.count() - 1
        for index in range(self._message_layout.count()):
            item = self._message_layout.itemAt(index)
            if item is not None and item.widget() is self._thinking_bubble:
                return index
        self._thinking_bubble = None
        return self._message_layout.count() - 1

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._resize_user_messages()
        self._sync_scroll_to_bottom_button_geometry()

    def _event_author_label(self, author: ChatbotEventAuthor) -> str:
        if author is ChatbotEventAuthor.USER:
            return "You"
        if author is ChatbotEventAuthor.TOOL:
            return "Tool"
        return "Xenix"

    def _resize_user_messages(self) -> None:
        width = self._message_column.width()
        for index in range(self._message_layout.count()):
            item = self._message_layout.itemAt(index)
            widget = item.widget()
            if isinstance(widget, (ChatMessageBubble, ToolCallItem, ConnectionRetryItem, UsageOverviewItem)):
                widget.set_available_width(width)

    def _scroll_to_latest(self, *, settle_ticks: int = 4, force: bool = False) -> None:
        if not force and not self._auto_follow_latest:
            self._sync_scroll_to_bottom_button_visibility()
            return
        self._auto_follow_latest = True
        self._scroll_to_latest_token += 1
        self._scroll_to_latest_after_layout(max(0, settle_ticks), self._scroll_to_latest_token)

    def _scroll_to_latest_after_layout(self, remaining_ticks: int, token: int) -> None:
        if not self._is_scroll_target_alive():
            return
        if token != self._scroll_to_latest_token:
            return
        if remaining_ticks == 0:
            scrollbar = self._scroll.verticalScrollBar()
            self._scrollbar_adjusting = True
            try:
                scrollbar.setValue(scrollbar.maximum())
            finally:
                self._scrollbar_adjusting = False
            self._auto_follow_latest = True
            self._sync_scroll_to_bottom_button_visibility()
            self._want_earlier()
            return
        QTimer.singleShot(0, lambda: self._scroll_to_latest_after_layout(remaining_ticks - 1, token))

    def _handle_scroll_value_changed(self, value: int) -> None:
        if self._scrollbar_adjusting:
            self._sync_scroll_to_bottom_button_visibility()
            return
        self._auto_follow_latest = self._is_scroll_at_bottom()
        if not self._auto_follow_latest:
            self._cancel_pending_scroll_to_latest()
        if self._distance_from_end is not None:
            self._distance_from_end = self._scroll.verticalScrollBar().maximum() - value
        self._want_earlier()
        self._sync_scroll_to_bottom_button_visibility()

    def _handle_scroll_range_changed(self, _minimum: int, maximum: int) -> None:
        if self._auto_follow_latest:
            self._scroll_to_latest(settle_ticks=0, force=True)
            return
        if self._distance_from_end is not None:
            self._scrollbar_adjusting = True
            try:
                self._scroll.verticalScrollBar().setValue(maximum - self._distance_from_end)
            finally:
                self._scrollbar_adjusting = False
        self._sync_scroll_to_bottom_button_visibility()

    def _handle_scroll_to_bottom_clicked(self) -> None:
        bar = self._scroll.verticalScrollBar()
        ms = motion.duration(self, 175)
        # A long animated sweep makes distant content unreadable.
        if ms and bar.maximum() - bar.value() <= 2 * bar.pageStep():
            tween(self._jump, bar.value(), bar.maximum(), ms)
        else:
            self._finish_jump()

    def _finish_jump(self) -> None:
        self._scroll_to_latest(force=True, settle_ticks=0)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._want_earlier()

    def hideEvent(self, event: QHideEvent) -> None:
        self._jump.stop()
        super().hideEvent(event)

    def _cancel_pending_scroll_to_latest(self) -> None:
        self._scroll_to_latest_token += 1

    def _is_scroll_at_bottom(self) -> bool:
        scrollbar = self._scroll.verticalScrollBar()
        return scrollbar.value() >= scrollbar.maximum() - _SCROLL_FOLLOW_THRESHOLD

    def _sync_scroll_to_bottom_button_visibility(self) -> None:
        if not self._is_scroll_target_alive():
            return
        scrollbar = self._scroll.verticalScrollBar()
        visible = scrollbar.maximum() > 0 and not self._is_scroll_at_bottom()
        self._scroll_to_bottom_button.setVisible(visible)
        self._sync_scroll_to_bottom_button_geometry()
        if visible:
            self._scroll_to_bottom_button.raise_()

    def _sync_scroll_to_bottom_button_geometry(self) -> None:
        if not self._is_scroll_target_alive():
            return
        button = self._scroll_to_bottom_button
        scroll_geometry = self._scroll.geometry()
        x = scroll_geometry.x() + max(0, (scroll_geometry.width() - button.width()) // 2)
        y = scroll_geometry.y() + max(0, scroll_geometry.height() - button.height() - 14)
        button.move(x, y)
        nav = self._navigation
        right = self.width() - (self._scroll.verticalScrollBar().sizeHint().width() if self._scroll.verticalScrollBar().isVisible() else 0)
        nav.move(right - nav.width() - 4, self.height() - nav.height())

    def _is_scroll_target_alive(self) -> bool:
        try:
            return isValid(self) and isValid(self._scroll) and isValid(self._scroll_to_bottom_button)
        except RuntimeError:
            return False


__all__ = ["ChatTimeline"]
