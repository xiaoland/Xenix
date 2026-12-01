"""Present caught and unhandled runtime exceptions on the desktop UI thread."""

from __future__ import annotations

from collections import deque

from PySide6.QtCore import QCoreApplication, QObject, Qt, QThread, Signal, Slot
from PySide6.QtWidgets import QApplication

from ..exceptions import install_exception_hooks


class _ExceptionPresenter(QObject):
    requested = Signal(str)

    def __init__(self, app: QApplication) -> None:
        super().__init__(app)
        self._active: set[str] = set()
        self._pending: deque[str] = deque()
        self._showing = False
        self.requested.connect(self.show, Qt.ConnectionType.QueuedConnection)

    def present(self, summary: str, defer: bool) -> None:
        if QApplication.instance() is None:
            return
        if not defer and QThread.currentThread() == self.thread():
            self.show(summary)
        else:
            self.requested.emit(summary)

    @Slot(str)
    def show(self, summary: str) -> None:
        # A polling callback may fail again while a modal dialog processes events.
        # Keep the existing report visible instead of opening recursive dialogs.
        if summary in self._active:
            return
        self._active.add(summary)
        self._pending.append(summary)
        if self._showing:
            return
        self._showing = True
        try:
            while self._pending:
                current = self._pending.popleft()
                try:
                    self._show_dialog(current)
                finally:
                    self._active.discard(current)
        finally:
            self._showing = False

    def _show_dialog(self, summary: str) -> None:
        from .dialogs import show_message

        app = QApplication.instance()
        if not isinstance(app, QApplication):
            return
        for window in app.topLevelWindows():
            if window.type() == Qt.WindowType.SplashScreen:
                window.hide()
        show_message(
            "error",
            app.activeWindow(),
            QCoreApplication.translate("Exceptions", "Xenix"),
            QCoreApplication.translate("Exceptions", "An unexpected error occurred. Check the log file for details."),
            details=summary,
        )


_presenter: _ExceptionPresenter | None = None


def install_desktop_exception_hooks(app: QApplication) -> None:
    """Install the presenter on the thread that owns the desktop application."""
    global _presenter
    if QThread.currentThread() != app.thread():
        raise RuntimeError("Exception hooks must be installed on the GUI thread.")
    if _presenter is not None:
        _presenter.deleteLater()
    _presenter = _ExceptionPresenter(app)
    install_exception_hooks(_presenter.present)
