"""Chat timeline: message/event entry maintenance, scrolling, and display.

``ChatTimeline`` owns the message column, the scroll area, the scroll-to-bottom
button, and the per-event widget registry.  It renders canonical Chatbot events
and re-emits link activations; it never reaches into the composer.
"""

from __future__ import annotations

from types import SimpleNamespace

from PySide6.QtCore import QEvent, QPoint, QPropertyAnimation, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QHideEvent, QPalette
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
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
from ..design import apply_theme, style_button, style_scrollbar
from ..icons import scroll_to_bottom_icon
from .. import motion
from ..motion import PopIn, reveal, tween
from ..semantic_identity import identify
from .answer_panel import AnswerPanel
from .presentation import ArtifactResolver, ChatbotBlock, coerce_blocks, event_display_blocks
from .widgets import ChatMessageBubble, ConnectionRetryItem, ToolCallItem, UsageOverviewItem

_SCROLL_FOLLOW_THRESHOLD = 24


class _MessageContainer(QWidget):
    """The scrolled message column, sized by height-for-width alone.

    Wrapping labels report a two-line minimum measured at a narrow width; summed over a
    long conversation that overstates the column and leaves blank space under the last
    message. The scroll area already sizes the column by its height for the viewport width.
    """

    def minimumSizeHint(self) -> QSize:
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
        self._thinking_bubble: ChatMessageBubble | None = None
        self._event_widgets_by_id: dict[int | str, QWidget] = {}
        self._message_bubbles_by_id: dict[int | str, ChatMessageBubble] = {}
        self._answers: dict[str, AnswerPanel] = {}
        # A committed answer document stays hidden behind its preview until it has rendered.
        self._awaiting: AnswerPanel | None = None
        self._handoff: tuple[ChatMessageBubble, AnswerPanel] | None = None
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
        style_scrollbar(scrollbar, transient=True)
        self._jump = QPropertyAnimation(scrollbar, b"value", self)
        self._jump.finished.connect(self._finish_jump)
        scrollbar.actionTriggered.connect(self._jump.stop)
        scrollbar.sliderPressed.connect(self._jump.stop)
        scrollbar.valueChanged.connect(self._handle_scroll_value_changed)
        scrollbar.rangeChanged.connect(self._handle_scroll_range_changed)

        self._scroll_to_bottom_button = QToolButton(self)
        self._scroll_to_bottom_button.setObjectName("scrollToBottomButton")
        self._scroll_to_bottom_button.setFixedSize(36, 36)
        self._scroll_to_bottom_button.setIcon(scroll_to_bottom_icon())
        self._scroll_to_bottom_button.setIconSize(QSize(18, 18))
        self._scroll_to_bottom_button.setAutoRaise(True)
        style_button(self._scroll_to_bottom_button, compact=True)
        shadow = QGraphicsDropShadowEffect(self._scroll_to_bottom_button)
        shadow.setBlurRadius(14.0)
        shadow.setOffset(0.0, 2.0)
        shadow.setColor(QColor(24, 25, 29, 40))
        self._scroll_to_bottom_button.setGraphicsEffect(shadow)
        self._scroll_to_bottom_button.clicked.connect(self._handle_scroll_to_bottom_clicked)
        self._scroll_to_bottom_button.hide()
        self._jump_in = PopIn(self._scroll_to_bottom_button)
        identify(self._scroll_to_bottom_button, "chat.timeline.scroll-to-bottom")

        root = QVBoxLayout(self)
        root.setObjectName("chatTimelineRootLayout")
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._scroll, 1)

        self.retranslate_ui()
        self._sync_scroll_to_bottom_button_geometry()
        self._sync_scroll_to_bottom_button_visibility()

    def retranslate_ui(self) -> None:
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
        preview = self._take_preview()
        self.hide_thinking_indicator()
        retained = {event.id: event.interactive_answer for event in events if event.interactive_answer}
        for key, panel in list(self._answers.items()):
            if retained.get(key) != panel.answer:
                self._answers.pop(key).stop()
        self._clear_widgets()
        for event in events:
            self.add_event(event, auto_scroll=False)
        self._hand_over(preview)
        self._auto_follow_latest = True
        self._scroll_to_latest(force=True)

    def reveal_submission(self) -> None:
        # One acknowledgement, even when the harness replaces the complete timeline.
        bubble = next((item for item in reversed(self._message_bubbles_by_id.values()) if item.is_user_message), None)
        if bubble is not None:
            QTimer.singleShot(0, bubble, lambda: reveal(bubble))

    def refresh_answer_preference(self) -> None:
        enabled = answer_ui.enabled()
        for panel in self._answers.values():
            if not enabled and panel.worker is not None:
                panel.stop()
            panel.setVisible(enabled or not panel.answer.prose)

    def stop_answers(self) -> None:
        for panel in self._answers.values():
            if panel.worker is not None:
                panel.stop()

    def clear_messages(self) -> None:
        self.stop_answers()
        self._answers.clear()
        self._clear_widgets()

    def _clear_widgets(self) -> None:
        self._jump.stop()
        self._thinking_bubble = None
        self._event_widgets_by_id.clear()
        self._message_bubbles_by_id.clear()
        while self._message_layout.count() > 1:
            item = self._message_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                self._discard(widget)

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

    def _insert_item(
        self,
        widget: ChatMessageBubble | ToolCallItem | ConnectionRetryItem | UsageOverviewItem,
        event_id: int | str | None,
        auto_scroll: bool,
    ) -> None:
        """Keep layout order and event lookup in sync before following a new entry."""
        widget.set_available_width(self._message_column.width())
        self._message_layout.insertWidget(self._message_insert_index(), widget)
        if event_id is not None:
            self._event_widgets_by_id[event_id] = widget
        if auto_scroll:
            self._scroll_to_latest()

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
            self._insert_item(tool, event.id, auto_scroll)
            return tool
        if event.kind is ChatbotEventKind.USAGE:
            usage = UsageOverviewItem(event, parent=self)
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
        created = panel is None
        if panel is None:
            panel = AnswerPanel(answer, bubble, markdown=bubble.markdown_view)
            self._answers[event.id] = panel
            panel.live_changed.connect(lambda live, bubble=bubble: bubble.show_static_text(not live))
            panel.draft_requested.connect(self.draft_requested.emit)
            panel.reply_requested.connect(self.reply_requested.emit)
            panel.activation_requested.connect(self._activate_answer)
        bubble.attach_answer(panel)
        if created and answer.auto_start and answer.source:
            self._activate_answer(panel)
        if answer.document and panel.status == "loading":
            self._awaiting = panel

    def _activate_answer(self, panel: AnswerPanel) -> None:
        # The user may have disabled interaction while this snapshot was in flight.
        if not answer_ui.enabled():
            panel.hide()
            return
        # Only one answer owns an active guest in this timeline.
        self.stop_answers()
        panel.start()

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
        preview = self._take_preview()
        self.hide_thinking_indicator()
        try:
            self._apply_committed_event(event, auto_scroll=auto_scroll)
        finally:
            self._hand_over(preview)

    def _apply_committed_event(self, event: ChatbotEvent, *, auto_scroll: bool) -> None:
        display_blocks = event_display_blocks(event)
        if event.kind is ChatbotEventKind.TEXT and not display_blocks:
            self._remove_event_widget(event.id)
            for source_id in event.source_message_ids:
                if source_id != event.id:
                    self._remove_event_widget(source_id)
            return
        existing = self._event_widgets_by_id.get(event.id)
        if existing is None:
            self.add_event(event, auto_scroll=auto_scroll)
            return
        if isinstance(existing, (ToolCallItem, ConnectionRetryItem, UsageOverviewItem)):
            existing.set_event(event)
        elif isinstance(existing, ChatMessageBubble):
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

    def _take_preview(self) -> ChatMessageBubble | None:
        """Detach the bubble showing a preview so the committed answer can replace it without a jump."""
        if self._handoff is not None:
            preview, _ = self._handoff
            self._handoff = None
        elif self._thinking_bubble is not None and self._thinking_bubble.has_preview:
            preview = self._thinking_bubble
            self._thinking_bubble = None
        else:
            return None
        for event_id, widget in list(self._event_widgets_by_id.items()):
            if widget is preview:
                self._event_widgets_by_id.pop(event_id, None)
        self._message_layout.removeWidget(preview)
        return preview

    def _hand_over(self, preview: ChatMessageBubble | None) -> None:
        panel, self._awaiting = self._awaiting, None
        if preview is None:
            return
        bubble = panel.parentWidget() if panel is not None and isValid(panel) and panel.status == "loading" else None
        while bubble is not None and not isinstance(bubble, ChatMessageBubble):
            bubble = bubble.parentWidget()
        index = self._message_layout.indexOf(bubble) if bubble is not None else -1
        if panel is None or bubble is None or index < 0:
            self._discard(preview)
            return
        self._message_layout.insertWidget(index, preview)
        bubble.hide()
        self._handoff = (preview, panel)

        def finish(*_args: object) -> None:
            if self._handoff is None or self._handoff[0] is not preview:
                return
            self._handoff = None
            if isValid(bubble):
                bubble.show()
            if isValid(preview):
                self._message_layout.removeWidget(preview)
                self._discard(preview)

        panel.live_changed.connect(finish)
        if panel.worker is not None:
            panel.worker.failed.connect(finish)
        QTimer.singleShot(5000, finish)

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
        if self._thinking_bubble is None:
            return self._message_layout.count() - 1
        for index in range(self._message_layout.count()):
            item = self._message_layout.itemAt(index)
            if item is not None and item.widget() is self._thinking_bubble:
                return index
        self._thinking_bubble = None
        return self._message_layout.count() - 1

    def resizeEvent(self, event) -> None:  # type: ignore[override]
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
            return
        QTimer.singleShot(0, lambda: self._scroll_to_latest_after_layout(remaining_ticks - 1, token))

    def _handle_scroll_value_changed(self, _value: int) -> None:
        if self._scrollbar_adjusting:
            self._sync_scroll_to_bottom_button_visibility()
            return
        self._auto_follow_latest = self._is_scroll_at_bottom()
        if not self._auto_follow_latest:
            self._cancel_pending_scroll_to_latest()
        self._sync_scroll_to_bottom_button_visibility()

    def _handle_scroll_range_changed(self, _minimum: int, _maximum: int) -> None:
        if self._auto_follow_latest:
            self._scroll_to_latest(settle_ticks=0, force=True)
            return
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
        entering = visible and self._scroll_to_bottom_button.isHidden()
        self._scroll_to_bottom_button.setVisible(visible)
        if visible:
            self._sync_scroll_to_bottom_button_geometry()
            self._scroll_to_bottom_button.raise_()
            if entering:
                self._jump_in.play(6)

    def _sync_scroll_to_bottom_button_geometry(self) -> None:
        if not self._is_scroll_target_alive():
            return
        button = self._scroll_to_bottom_button
        scroll_geometry = self._scroll.geometry()
        x = scroll_geometry.x() + max(0, (scroll_geometry.width() - button.width()) // 2)
        y = scroll_geometry.y() + max(0, scroll_geometry.height() - button.height() - 14)
        self._jump_in.place(QPoint(x, y))

    def _is_scroll_target_alive(self) -> bool:
        try:
            return isValid(self) and isValid(self._scroll) and isValid(self._scroll_to_bottom_button)
        except RuntimeError:
            return False


__all__ = ["ChatTimeline"]
