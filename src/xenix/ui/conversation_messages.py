"""Copy, edit, and confirm replacement of canonical user messages."""

from collections.abc import Callable
from uuid import uuid4

from PySide6.QtCore import QCoreApplication
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QDialog

from ..exceptions import XenixError
from ..services.agent.contracts import ChatSession, SubmitUserTurnInput
from ..services.llm.conversation_models import UserMessageReplacement
from .chatbot import ThreadDetailView
from .conversation.clipboard import message_clipboard
from .conversation.inputs import Submission
from .conversation.message_editor import UserMessageEditor
from .conversation_source_files import resolve_source_input
from .dialogs import confirm_action


class ConversationMessages:
    def __init__(
        self, session: ChatSession, view: ThreadDetailView, current_locale: Callable[[], str],
    ) -> None:
        self._agent_harness_service = session
        self._thread_detail_view = view
        self._current_locale = current_locale

    def copy(self, thread_id: int | None, message_id: int) -> bool:
        if thread_id is None:
            return False
        try:
            draft = self._agent_harness_service.message_draft(thread_id, message_id)
        except XenixError as exc:
            self._thread_detail_view.show_operation_error(str(exc))
            return False
        QGuiApplication.clipboard().setMimeData(message_clipboard(draft.text, draft.paths))
        bubble = self._thread_detail_view.timeline.message_bubbles_by_id.get(message_id)
        if bubble is not None:
            bubble.confirm_copy()
        if any(attachment.path is None for attachment in draft.attachments):
            self._thread_detail_view.show_operation_status(QCoreApplication.translate("ChatWorkspace", "Some attachment paths are unavailable."))
        return True

    def edit(self, thread_id: int | None, message_id: int) -> Submission | None:
        if thread_id is None:
            return None
        try:
            draft = self._agent_harness_service.message_draft(thread_id, message_id)
        except XenixError as exc:
            self._thread_detail_view.show_operation_error(str(exc))
            return None
        editor = UserMessageEditor(draft, self._thread_detail_view)
        if editor.exec() != QDialog.DialogCode.Accepted:
            return None
        dataset_ids, paths = editor.attachments()
        try:
            entry = Submission(SubmitUserTurnInput(
                thread_id=thread_id,
                text=editor.editor.toPlainText().strip(),
                source_attachments=[resolve_source_input(path) for path in paths],
                fq_model_key=self._thread_detail_view.selected_fq_model_key() or None,
                interface_locale=self._current_locale(),
                client_submission_id=uuid4().hex,
                replacement=UserMessageReplacement(message_id=message_id, retained_dataset_ids=dataset_ids),
            ))
        except (OSError, ValueError) as exc:
            self._thread_detail_view.show_operation_error(str(exc))
            return None
        self._thread_detail_view.clear_operation_notification()
        return entry

    def confirm_edit(
        self, thread_id: int | None, entry: Submission, confirmation_text: Callable[[int], str],
    ) -> bool:
        replacement = entry.input.replacement
        assert thread_id is not None and replacement is not None
        try:
            draft = self._agent_harness_service.message_draft(thread_id, replacement.message_id)
        except XenixError as exc:
            self._thread_detail_view.show_operation_error(str(exc))
            return False
        following = draft.following_ids
        if following and not confirm_action(
            self._thread_detail_view,
            QCoreApplication.translate("ChatWorkspace", "Replace this message?"),
            confirmation_text(len(following)),
            destructive=True,
            cancel_button=True,
        ):
            return False
        entry.input.replacement = replacement.model_copy(update={"confirmed_following_ids": following})
        return True
