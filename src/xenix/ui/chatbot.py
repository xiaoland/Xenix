"""Chat shell: composition and signal forwarding.

``ThreadDetailView`` composes the ``ChatTimeline`` (message/event display and
scroll follow), the operation notification bar, and the ``ChatComposer`` (input,
attachments, submission intent), then forwards their signals through one stable
public surface.  It owns no timeline or composer private state itself.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QEvent, QTimer, Qt, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..services.ai_providers import ModelDisplay
from .conversation.composer import ChatComposer
from .conversation.draft_welcome import DraftStarters, DraftWelcome
from .conversation.example_requests import ExampleRequestRotator
from .conversation.presentation import ComposerAttachmentState, ComposerAttachmentStatus
from .conversation.queue_panel import MessageQueuePanel
from .conversation.timeline import ChatTimeline
from .conversation.widgets import (
    AttachmentChip,
    AutoGrowingTextEdit,
    ChatMessageBubble,
    ConnectionRetryItem,
    ToolCallItem,
    UsageOverviewItem,
)
from .design import COLORS, apply_theme, style_button, style_panel
from .icons import icon, remove_icon, status_error_icon
from .semantic_identity import identify


class _OperationNotificationBar(QFrame):
    """Transient feedback for UI operations that are not conversation events."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("chatOperationNotification")
        self.setFrameShape(QFrame.StyledPanel)
        self.setFrameShadow(QFrame.Raised)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        self._icon = QLabel(self)
        self._icon.setObjectName("chatOperationNotificationIcon")
        self._icon.setAlignment(Qt.AlignTop | Qt.AlignHCenter)
        self._icon.setFixedWidth(24)

        self._message = identify(QLabel(self), "chat.notification.message")
        self._message.setObjectName("chatOperationNotificationMessage")
        self._message.setWordWrap(True)
        self._message.setTextInteractionFlags(Qt.TextSelectableByMouse)

        self._close_button = QToolButton(self)
        self._close_button.setObjectName("chatOperationNotificationClose")
        self._close_button.setAutoRaise(True)
        self._close_button.setIcon(remove_icon())
        style_button(self._close_button, "quiet", compact=True)
        self._close_button.clicked.connect(self.dismiss)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 9, 8, 9)
        layout.setSpacing(8)
        layout.addWidget(self._icon)
        layout.addWidget(self._message, 1)
        layout.addWidget(self._close_button, 0, Qt.AlignTop)

        self._dismiss_timer = QTimer(self)
        self._dismiss_timer.setSingleShot(True)
        self._dismiss_timer.timeout.connect(self.dismiss)
        self.retranslate_ui()
        self.hide()

    def retranslate_ui(self) -> None:
        self._close_button.setToolTip(self.tr("Close"))
        self._close_button.setAccessibleName(self.tr("Close"))

    def show_message(self, message: str, *, error: bool, timeout_ms: int | None = 6000) -> None:
        text = message.strip()
        if not text:
            return
        style_panel(self, "error" if error else "info")
        indicator = status_error_icon() if error else icon("ph.info", color=COLORS.info)
        self._icon.setPixmap(indicator.pixmap(18, 18))
        self._message.setText(text)
        self.show()
        self.raise_()
        if timeout_ms is None:
            self._dismiss_timer.stop()
        else:
            self._dismiss_timer.start(timeout_ms)

    def dismiss(self) -> None:
        self._dismiss_timer.stop()
        self.hide()


class ThreadDetailView(QWidget):
    message_submitted = Signal(str, list, str)
    steering_submitted = Signal(str, list, str)
    message_edit_requested = Signal(object)
    message_copy_requested = Signal(object)
    files_attached = Signal(list)
    attachment_removed = Signal(str)
    service_link_activated = Signal(str)
    source_file_activated = Signal(str)
    stop_requested = Signal()
    step_budget_continue_requested = Signal()
    step_budget_stop_requested = Signal()
    model_selected = Signal(str)

    def __init__(self, parent: QWidget | None = None, *, fixed_model: str | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("threadDetailView")
        apply_theme(self)

        self.timeline = ChatTimeline(self)
        self.composer = ChatComposer(self, fixed_model=fixed_model)
        self.message_queue = MessageQueuePanel(self)
        self.notification_bar = _OperationNotificationBar(self)
        self.welcome = DraftWelcome(self)
        self.starters = DraftStarters(self)
        self.welcome.hide()
        self.starters.hide()
        send = self.composer.findChild(QPushButton, "sendButton")
        self._examples = ExampleRequestRotator(
            self.composer.editor, self.welcome.onboarding_questions, guards=(send,) if send else (), parent=self,
        )
        self.starters.prompt_chosen.connect(self._use_starter)

        self.composer.message_submitted.connect(self.message_submitted.emit)
        self.composer.steering_submitted.connect(self.steering_submitted.emit)
        self.composer.files_attached.connect(self.files_attached.emit)
        self.composer.attachment_removed.connect(self.attachment_removed.emit)
        self.composer.stop_requested.connect(self.stop_requested.emit)
        self.composer.step_budget_continue_requested.connect(self.step_budget_continue_requested.emit)
        self.composer.step_budget_stop_requested.connect(self.step_budget_stop_requested.emit)
        self.composer.model_selected.connect(self.model_selected.emit)
        self.timeline.service_link_activated.connect(self.service_link_activated.emit)
        self.timeline.source_file_activated.connect(self.source_file_activated.emit)
        self.timeline.message_edit_requested.connect(self.message_edit_requested.emit)
        self.timeline.message_copy_requested.connect(self.message_copy_requested.emit)
        self.timeline.draft_requested.connect(self._add_answer_draft)
        self.timeline.reply_requested.connect(self._send_answer_reply)

        root = QVBoxLayout(self)
        root.setObjectName("threadDetailLayout")
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        root.addStretch(0)
        root.addWidget(self.welcome, 0)
        root.addWidget(self.timeline, 1)
        root.addWidget(self.notification_bar, 0)
        root.addWidget(self.message_queue, 0)
        root.addWidget(self.composer, 0)
        root.addWidget(self.starters, 0)
        root.addStretch(0)
        self._root_layout = root

    def retranslate_ui(self) -> None:
        self.welcome.retranslate_ui()
        self.starters.retranslate_ui()
        self.timeline.retranslate_ui()
        self.notification_bar.retranslate_ui()
        self.message_queue.retranslate_ui()
        self.composer.retranslate_ui()
        if self._examples.active:
            self._examples.start(self._examples.index)

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)

    # Timeline forwarding -----------------------------------------------------

    def _add_answer_draft(self, text: str) -> None:
        editor = self.composer.editor
        if editor.isEnabled() and not editor.isReadOnly():
            editor.appendPlainText(text)
            editor.setFocus()

    def _send_answer_reply(self, text: str, attach: bool) -> None:
        editor = self.composer.editor
        if not editor.isEnabled():
            return
        if not attach:
            # A clicked reply is a complete user message; the composer draft and attachments stay as they are.
            self.message_submitted.emit(text, [], self.selected_fq_model_key())
            return
        # The reply travels with the picked files through the composer, which imports them first.
        if self._examples.owns(editor.toPlainText()):
            self._examples.stop(clear=True)
        self.composer.send_with_files(text)

    def set_artifact_resolver(self, resolver: Any) -> None:
        self.timeline.set_artifact_resolver(resolver)

    def render_events(self, events: list[Any]) -> None:
        self.timeline.render_events(events)

    def clear_messages(self) -> None:
        self.timeline.clear_messages()

    def _use_starter(self, text: str) -> None:
        editor = self.composer.editor
        if editor.isEnabled() and not editor.isReadOnly():
            self._examples.stop()
            editor.setPlainText(text)
            editor.moveCursor(QTextCursor.MoveOperation.End)
            editor.setFocus()

    def set_draft_view(self, draft: bool, *, onboarding: bool = False, question: int | None = None) -> None:
        """Every draft shows the welcome and starters; the first conversation's draft also rotates example requests."""
        onboarding = draft and onboarding
        self.timeline.setVisible(not draft)
        self.welcome.setVisible(draft)
        self.starters.setVisible(draft)
        editor = self.composer.editor
        untouched = not editor.toPlainText() or self._examples.owns(editor.toPlainText())
        if onboarding and untouched:
            self._examples.start(question)
        elif untouched and self._examples.owns(editor.toPlainText()):
            # A plain new analysis does not inherit an example the user never touched.
            self._examples.stop(clear=draft)
        else:
            self._examples.stop()
        self._root_layout.setStretch(0, int(draft))
        self._root_layout.setStretch(self._root_layout.count() - 1, int(draft))

    def apply_chatbot_event(self, event: Any, *, auto_scroll: bool = True) -> None:
        self.timeline.apply_chatbot_event(event, auto_scroll=auto_scroll)

    def hide_thinking_indicator(self) -> None:
        self.timeline.hide_thinking_indicator()

    def show_error(self, message: str) -> None:
        self.timeline.show_error(message)

    def show_operation_error(self, message: str) -> None:
        self.notification_bar.show_message(message, error=True)

    def show_submission_error(self, message: str) -> None:
        self.notification_bar.show_message(message, error=True, timeout_ms=None)

    def show_operation_status(self, message: str) -> None:
        self.notification_bar.show_message(message, error=False)

    def clear_operation_notification(self) -> None:
        self.notification_bar.dismiss()

    # Composer forwarding -----------------------------------------------------

    def set_running(self, running: bool) -> None:
        self.composer.set_running(running)
        self.timeline.set_running(running)

    def begin_composer_submission(self, attachment_paths: list[str]) -> None:
        self.composer.begin_composer_submission(attachment_paths)

    def acknowledge_composer_submission(self) -> None:
        self.composer.acknowledge_composer_submission()

    def abort_composer_submission(self) -> None:
        self.composer.abort_composer_submission()

    def set_model_options(
        self,
        options: list[tuple[str, str]],
        *,
        selected_fq_model_key: str | None = None,
        details: dict[str, ModelDisplay] | None = None,
    ) -> None:
        self.composer.set_model_options(
            options,
            selected_fq_model_key=selected_fq_model_key, details=details,
        )

    def set_selected_fq_model_key(self, fq_model_key: str | None) -> bool:
        return self.composer.set_selected_fq_model_key(fq_model_key)

    def selected_fq_model_key(self) -> str:
        return self.composer.selected_fq_model_key()

    def restore_composer(self, text: str, file_paths: list[str]) -> None:
        self.composer.restore_composer(text, file_paths)

    def set_attachment_status(
        self,
        path: str,
        status: ComposerAttachmentStatus,
        *,
        error: str | None = None,
    ) -> None:
        self.composer.set_attachment_status(path, status, error=error)

    def show_step_confirmation(self, message: str) -> None:
        self.composer.show_step_confirmation(message)

    def clear_step_confirmation(self) -> None:
        self.composer.clear_step_confirmation()


__all__ = [
    "ThreadDetailView",
    "ComposerAttachmentStatus",
    "ComposerAttachmentState",
    "ChatMessageBubble",
    "ToolCallItem",
    "ConnectionRetryItem",
    "UsageOverviewItem",
    "AttachmentChip",
    "AutoGrowingTextEdit",
]
