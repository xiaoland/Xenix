"""Synchronize the composer model picker with persisted conversation choices."""

from ..exceptions import XenixError, report_exception
from ..services.agent.contracts import ChatModels, ChatSession
from ..services.llm import ConversationSnapshot
from .chatbot import ThreadDetailView


class ConversationModelSelection:
    def __init__(self, session: ChatSession, models: ChatModels, view: ThreadDetailView) -> None:
        self._agent_harness_service = session
        self._llm_service = models
        self._thread_detail_view = view

    def refresh(self, thread_id: int | None, idle: bool) -> None:
        models = self._llm_service.model_options()
        options = [(option.fq_model_key, option.label) for option in models]
        details = {m.fq_model_key: m.display for m in models if m.display}
        selected: str | None = None
        if thread_id is not None and idle:
            try:
                selected = self._agent_harness_service.get_thread_snapshot(
                    thread_id
                ).thread.selected_fq_model_key
            except Exception as exc:
                report_exception(exc)
                selected = None
        else:
            selected = self._thread_detail_view.selected_fq_model_key() or None
        if not any(key == selected for key, _ in options):
            selected = self._llm_service.default_fq_model_key()
        self._thread_detail_view.set_model_options(options, selected_fq_model_key=selected, details=details)

    def from_snapshot(self, snapshot: ConversationSnapshot) -> None:
        if not self._thread_detail_view.set_selected_fq_model_key(snapshot.thread.selected_fq_model_key):
            self._thread_detail_view.set_selected_fq_model_key(self._llm_service.default_fq_model_key())

    def restore_draft(self, draft_model: str) -> None:
        self._thread_detail_view.set_selected_fq_model_key(draft_model or self._llm_service.default_fq_model_key())

    def select(self, thread_id: int | None, idle: bool, fq_model_key: str) -> None:
        if thread_id is None or not idle:
            return
        try:
            snapshot = self._agent_harness_service.set_thread_model(thread_id, fq_model_key)
        except Exception as exc:
            if not isinstance(exc, XenixError):
                report_exception(exc)
            self._thread_detail_view.show_operation_error(str(exc))
            try:
                current = self._agent_harness_service.get_thread_snapshot(thread_id)
            except Exception:
                self.refresh(thread_id, idle)
            else:
                self.from_snapshot(current)
            return
        self.from_snapshot(snapshot)
