"""Generate a title proposal and apply it while the history request is current."""

import logging
import threading
import weakref
from collections.abc import Callable

from PySide6.QtCore import QCoreApplication, QObject, Qt, Signal
from PySide6.QtWidgets import QProgressDialog, QWidget
from shiboken6 import isValid

from ..dialogs import prompt_text, show_message, style_progress_dialog
from .contracts import HistoryPort


TitleExecutor = Callable[
    [int, Callable[[str], None], Callable[[Exception], None]], None
]


class TitleGeneration(QObject):
    """Present generated titles only while their thread and request remain live."""

    _title_ready = Signal(int, int, object)

    def __init__(
        self, owner: QWidget, port: HistoryPort, executor: TitleExecutor | None,
        contains_thread: Callable[[int], bool], refresh: Callable[[int], None],
    ) -> None:
        super().__init__(owner)
        self._owner = owner
        self._port = port
        self._title_executor = executor or self._run_title_in_thread
        self._contains_thread = contains_thread
        self._refresh = refresh
        self._generation = 0
        self._active_title: tuple[int, int] | None = None
        self._title_progress: QProgressDialog | None = None

        self._title_ready.connect(self._receive_title)

    @property
    def active(self) -> bool:
        return self._active_title is not None

    @property
    def thread_id(self) -> int | None:
        return self._active_title[1] if self._active_title else None

    def start(self, thread_id: int) -> None:
        if not self._contains_thread(thread_id) or self._active_title is not None:
            return
        if not self._port.has_title_provider():
            show_message(
                "info",
                self._owner, QCoreApplication.translate("MainWindow", "Generate Thread Title"),
                QCoreApplication.translate("MainWindow", "Thread title model is not configured."),
            )
            return
        self._generation += 1
        generation = self._generation
        self._active_title = (generation, thread_id)
        self._show_title_progress()
        request_ref = weakref.ref(self)

        def deliver(result: str | Exception) -> None:
            request = request_ref()
            if request is None:
                return
            try:
                if isValid(request):
                    request._title_ready.emit(generation, thread_id, result)
            except RuntimeError:
                return

        try:
            self._title_executor(thread_id, deliver, deliver)
        except Exception as exc:
            logging.getLogger(__name__).exception("UI operation failed: %s", exc)
            self._close_title_progress()
            self._active_title = None
            show_message(
                "warning",
                self._owner, QCoreApplication.translate("MainWindow", "Generate Thread Title"), str(exc)
            )

    def _run_title_in_thread(
        self, thread_id: int, succeeded: Callable[[str], None], failed: Callable[[Exception], None]
    ) -> None:
        def run() -> None:
            try:
                succeeded(self._port.generate_thread_title(thread_id))
            except Exception as exc:
                failed(exc)
        threading.Thread(target=run, name="xenix-thread-title-generation", daemon=True).start()

    def _receive_title(self, generation: int, thread_id: int, result: str | Exception) -> None:
        if isinstance(result, Exception):
            self._fail_title(generation, thread_id, str(result))
        else:
            self._finish_title(generation, thread_id, result)

    def _finish_title(self, generation: int, thread_id: int, proposal: str) -> None:
        if not self._accept_title_result(generation, thread_id):
            return
        self._close_title_progress()
        title, accepted = prompt_text(
            self._owner, QCoreApplication.translate("MainWindow", "Apply Generated Title"),
            QCoreApplication.translate("MainWindow", "Thread name"), text=proposal,
        )
        if not accepted:
            if self._active_title == (generation, thread_id):
                self._active_title = None
            return
        if not self._accept_title_result(generation, thread_id):
            return
        self._active_title = None
        try:
            renamed = self._port.rename_thread(thread_id, title.strip() or None)
        except Exception as exc:
            logging.getLogger(__name__).exception("UI operation failed: %s", exc)
            show_message(
                "warning",
                self._owner, QCoreApplication.translate("MainWindow", "Generate Thread Title"), str(exc)
            )
            return
        self._refresh(renamed.id)

    def _fail_title(self, generation: int, thread_id: int, message: str) -> None:
        if not self._accept_title_result(generation, thread_id):
            return
        self._close_title_progress()
        self._active_title = None
        show_message(
            "warning",
            self._owner, QCoreApplication.translate("MainWindow", "Generate Thread Title"), message
        )

    def _accept_title_result(self, generation: int, thread_id: int) -> bool:
        return self._active_title == (generation, thread_id) and self._contains_thread(thread_id)

    def invalidate(self) -> None:
        self._generation += 1
        self._active_title = None
        self._close_title_progress()

    def _show_title_progress(self) -> None:
        self._close_title_progress()
        dialog = QProgressDialog(
            QCoreApplication.translate("MainWindow", "Generating thread title..."), "", 0, 0, self._owner
        )
        dialog.setObjectName("threadTitleProgressDialog")
        dialog.setWindowTitle(QCoreApplication.translate("MainWindow", "Generate Thread Title"))
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setMinimumDuration(0)
        dialog.setCancelButton(None)
        style_progress_dialog(dialog)
        self._title_progress = dialog
        dialog.show()

    def _close_title_progress(self) -> None:
        if self._title_progress is None:
            return
        dialog = self._title_progress
        self._title_progress = None
        dialog.close()
        dialog.deleteLater()
