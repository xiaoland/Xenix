"""Lifecycle coordinator for windows opened from the main shell.

The coordinator deliberately knows window factories, not application services.
This keeps production composition explicit while allowing the shell to request a
small set of window operations.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol, TypeAlias

from PySide6.QtCore import QCoreApplication, QObject, QTimer, Signal, SignalInstance
from PySide6.QtWidgets import QApplication, QWidget

from ..dialogs import show_message
from ..settings.contracts import SettingsTab


class _Window(Protocol):
    @property
    def destroyed(self) -> SignalInstance: ...

    def show(self) -> None: ...
    def raise_(self) -> None: ...
    def activateWindow(self) -> None: ...
    def retranslate_ui(self) -> None: ...
    def shutdown(self) -> None: ...


class _SettingsWindow(_Window, Protocol):
    @property
    def agent_settings_saved(self) -> SignalInstance: ...

    @property
    def interactive_answers_changed(self) -> SignalInstance: ...

    @property
    def software_update_requested(self) -> SignalInstance: ...

    def show_tab(self, tab: SettingsTab) -> None: ...
    def open_about(self) -> None: ...
    def set_update_operation_active(self, active: bool) -> None: ...


class _UpdateController(Protocol):
    @property
    def operation_active_changed(self) -> SignalInstance: ...

    @property
    def can_auto_check(self) -> bool: ...

    @property
    def active(self) -> bool: ...

    def start_background_check(self) -> None: ...
    def request_update(self) -> None: ...
    def retranslate_ui(self) -> None: ...
    def shutdown(self) -> None: ...


SettingsWindowFactory: TypeAlias = Callable[[QWidget], _SettingsWindow]
KnowledgeWindowFactory: TypeAlias = Callable[[QWidget, Callable[[], None]], _Window]


class AuxiliaryWindowCoordinator(QObject):
    """Own lazy auxiliary windows and their presentation-only wiring.

    It is parented to the shell as a QObject, so its timer and Qt connections die
    with the shell while the visible windows remain children of that shell.
    """

    settings_saved = Signal()
    interactive_answers_changed = Signal()

    def __init__(
        self,
        parent: QWidget,
        *,
        settings_factory: SettingsWindowFactory,
        knowledge_factory: KnowledgeWindowFactory | None,
        update_controller: _UpdateController | None = None,
    ) -> None:
        super().__init__(parent)
        self._owner = parent
        self._settings_factory = settings_factory
        self._knowledge_factory = knowledge_factory
        self._update_controller = update_controller
        self._settings_dialog: _SettingsWindow | None = None
        self._knowledge_dialog: _Window | None = None
        self._shutdown = False
        self._auto_check_timer = QTimer(self)
        self._auto_check_timer.setSingleShot(True)
        self._auto_check_timer.timeout.connect(self._start_auto_check)
        if update_controller is not None and update_controller.can_auto_check:
            self._auto_check_timer.start(1_000)

    def show_settings(self, *, tab: SettingsTab = SettingsTab.AI) -> None:
        if self._shutdown:
            return
        dialog = self._settings()
        dialog.show_tab(tab)
        self._show_and_activate(dialog)

    def show_about(self) -> None:
        if not self._shutdown:
            self._settings().open_about()

    def check_for_updates(self) -> None:
        self._request_update()

    def show_knowledge(self) -> None:
        if self._shutdown:
            return
        if self._knowledge_factory is None:
            show_message(
                "warning",
                self._owner,
                QCoreApplication.translate("MainWindow", "Knowledge Workspace"),
                QCoreApplication.translate(
                    "MainWindow", "Knowledge services are not available."
                ),
            )
            return
        dialog = self._knowledge_dialog
        if dialog is None:
            dialog = self._knowledge_factory(self._owner, self._open_knowledge_settings)
            self._knowledge_dialog = dialog
            dialog.destroyed.connect(self._forget_knowledge_dialog)
        self._show_and_activate(dialog)

    def retranslate_ui(self) -> None:
        if self._settings_dialog is not None:
            self._settings_dialog.retranslate_ui()
        if self._knowledge_dialog is not None:
            self._knowledge_dialog.retranslate_ui()
        if self._update_controller is not None:
            self._update_controller.retranslate_ui()

    def shutdown(self) -> None:
        if self._shutdown:
            return
        self._shutdown = True
        self._auto_check_timer.stop()
        if self._update_controller is not None:
            self._update_controller.shutdown()
        if self._settings_dialog is not None:
            self._settings_dialog.shutdown()
        if self._knowledge_dialog is not None:
            self._knowledge_dialog.shutdown()

    def _settings(self) -> _SettingsWindow:
        dialog = self._settings_dialog
        if dialog is None:
            dialog = self._settings_factory(self._owner)
            self._settings_dialog = dialog
            dialog.agent_settings_saved.connect(self.settings_saved)
            dialog.interactive_answers_changed.connect(self.interactive_answers_changed)
            dialog.destroyed.connect(self._forget_settings_dialog)
            self._wire_settings_updates(dialog)
        return dialog

    def _open_knowledge_settings(self) -> None:
        self.show_settings(tab=SettingsTab.KNOWLEDGE_BASE)

    def _wire_settings_updates(self, dialog: _SettingsWindow) -> None:
        dialog.software_update_requested.connect(self._request_update)
        controller = self._update_controller
        if controller is None:
            return
        controller.operation_active_changed.connect(self._set_update_operation_active)
        dialog.set_update_operation_active(controller.active)

    def _request_update(self) -> None:
        if self._shutdown:
            return
        if self._update_controller is not None:
            self._update_controller.request_update()
            return
        # Development runs and builds without an update feed keep the entry and say why it does nothing.
        show_message(
            "info",
            QApplication.activeWindow() or self._owner,
            QCoreApplication.translate("SoftwareUpdateController", "Updates"),
            QCoreApplication.translate("SoftwareUpdateController", "Updates are unavailable in this build."),
        )

    def _set_update_operation_active(self, active: bool) -> None:
        if not self._shutdown and self._settings_dialog is not None:
            self._settings_dialog.set_update_operation_active(active)

    def _start_auto_check(self) -> None:
        if self._shutdown or self._update_controller is None:
            return
        self._update_controller.start_background_check()

    @staticmethod
    def _show_and_activate(window: _Window) -> None:
        window.show()
        window.raise_()
        window.activateWindow()

    def _forget_settings_dialog(self, _object: object = None) -> None:
        self._settings_dialog = None

    def _forget_knowledge_dialog(self, _object: object = None) -> None:
        self._knowledge_dialog = None
