"""Service-link activation and progress owned by the conversation view."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from uuid import uuid4

from PySide6.QtCore import QCoreApplication, QObject, Qt, Signal
from PySide6.QtWidgets import QProgressDialog

from ..exceptions import XenixError, report_exception
from ..services.link_router import LinkRouter
from .chatbot import ThreadDetailView
from .dialogs import style_progress_dialog


@dataclass(frozen=True)
class _ServiceLinkActivationSucceeded:
    activation_id: str
    uri: str


@dataclass(frozen=True)
class _ServiceLinkActivationFailed:
    activation_id: str
    uri: str
    message: str


class ConversationLinks(QObject):
    _service_link_activation_succeeded = Signal(object)
    _service_link_activation_failed = Signal(object)

    def __init__(self, link_router: LinkRouter, view: ThreadDetailView) -> None:
        super().__init__(view)
        self._link_router = link_router
        self._thread_detail_view = view
        self._service_link_progress_dialog: QProgressDialog | None = None
        self._active_service_link_activation_ids: set[str] = set()
        self._service_link_activation_succeeded.connect(self._finish_service_link_activation)
        self._service_link_activation_failed.connect(self._fail_service_link_activation)

    def shutdown(self) -> None:
        self._active_service_link_activation_ids.clear()
        self._close_service_link_progress_if_idle()

    def activate(self, uri: str, thread_id: int | None) -> None:
        activation_id = uuid4().hex
        self._active_service_link_activation_ids.add(activation_id)
        self._show_service_link_progress()

        def run_activation() -> None:
            try:
                self._link_router.activate(uri, thread_id=thread_id)
            except Exception as exc:
                if not isinstance(exc, XenixError):
                    report_exception(exc)
                self._service_link_activation_failed.emit(
                    _ServiceLinkActivationFailed(
                        activation_id=activation_id,
                        uri=uri,
                        message=str(exc),
                    )
                )
                return
            self._service_link_activation_succeeded.emit(
                _ServiceLinkActivationSucceeded(
                    activation_id=activation_id,
                    uri=uri,
                )
            )

        threading.Thread(target=run_activation, name="xenix-service-link-activation", daemon=True).start()

    def _show_service_link_progress(self) -> None:
        if self._service_link_progress_dialog is not None:
            return
        dialog = QProgressDialog(
            QCoreApplication.translate("MainWindow", "Opening link..."),
            "",
            0,
            0,
            self._thread_detail_view,
        )
        dialog.setObjectName("serviceLinkProgressDialog")
        dialog.setWindowModality(Qt.WindowModality.NonModal)
        dialog.setMinimumDuration(0)
        dialog.setCancelButton(None)
        style_progress_dialog(dialog)
        self._service_link_progress_dialog = dialog
        self.retranslate_ui()
        dialog.show()

    def retranslate_ui(self) -> None:
        if self._service_link_progress_dialog is None:
            return
        self._service_link_progress_dialog.setLabelText(QCoreApplication.translate("MainWindow", "Opening link..."))
        self._service_link_progress_dialog.setWindowTitle(QCoreApplication.translate("MainWindow", "Open Link"))

    def _close_service_link_progress_if_idle(self) -> None:
        if self._active_service_link_activation_ids or self._service_link_progress_dialog is None:
            return
        dialog = self._service_link_progress_dialog
        self._service_link_progress_dialog = None
        dialog.close()
        dialog.deleteLater()

    def _finish_service_link_activation(self, result: object) -> None:
        if not isinstance(result, _ServiceLinkActivationSucceeded):
            return
        self._active_service_link_activation_ids.discard(result.activation_id)
        self._close_service_link_progress_if_idle()

    def _fail_service_link_activation(self, result: object) -> None:
        if not isinstance(result, _ServiceLinkActivationFailed):
            return
        if result.activation_id not in self._active_service_link_activation_ids:
            return
        self._active_service_link_activation_ids.discard(result.activation_id)
        self._close_service_link_progress_if_idle()
        self._thread_detail_view.show_operation_error(result.message)
