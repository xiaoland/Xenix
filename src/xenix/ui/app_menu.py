"""Application commands: keyboard shortcuts everywhere, plus the native menu bar on macOS.

Windows keeps its menu-less window; the same actions sit on the main window so their
shortcuts work there. On macOS Qt merges the role actions into the application menu.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QT_TRANSLATE_NOOP, QObject, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence
from PySide6.QtWidgets import QApplication, QMenu, QMenuBar, QWidget

from ..build_info import WEBSITE_URL

MACOS = sys.platform == "darwin"
Key = QKeySequence.StandardKey
Role = QAction.MenuRole

# Qt names the merged settings item itself from this context; current macOS calls it Settings.
QT_TRANSLATE_NOOP("MAC_APPLICATION_MENU", "Preferences...")


@dataclass(frozen=True)
class AppCommandHandlers:
    settings: Callable[[], None]
    about: Callable[[], None]
    check_for_updates: Callable[[], None]
    new_analysis: Callable[[], None]
    find: Callable[[], None]


def _focused(method: str) -> Callable[[], None]:
    def run() -> None:
        target = getattr(QApplication.focusWidget(), method, None)
        if callable(target):
            target()
    return run


def _active_window(method: str) -> Callable[[], None]:
    def run() -> None:
        window = QApplication.activeWindow()
        if window is not None:
            getattr(window, method)()
    return run


def _zoom() -> None:
    window = QApplication.activeWindow()
    if window is None:
        return
    if window.isMaximized():
        window.showNormal()
    else:
        window.showMaximized()


class AppCommands(QObject):
    def __init__(self, window: QWidget, handlers: AppCommandHandlers) -> None:
        super().__init__(window)
        self.settings = self._action(handlers.settings, Key.Preferences if MACOS else QKeySequence("Ctrl+,"), Role.PreferencesRole)
        self.new_analysis = self._action(handlers.new_analysis, Key.New)
        # Qt reads Ctrl as Command on macOS.
        self.find = self._action(handlers.find, QKeySequence("Ctrl+K"))
        window.addActions([self.settings, self.new_analysis, self.find])
        self.menu_bar: QMenuBar | None = None
        if MACOS:
            self._build_menu_bar(handlers)
        self.retranslate_ui()

    def _action(
        self, slot: Callable[[], None], shortcut: QKeySequence | QKeySequence.StandardKey | None = None,
        role: QAction.MenuRole = Role.NoRole,
    ) -> QAction:
        action = QAction(self)
        action.setMenuRole(role)
        if shortcut is not None:
            action.setShortcut(QKeySequence(shortcut))
        action.triggered.connect(lambda _checked=False: slot())
        return action

    def _build_menu_bar(self, handlers: AppCommandHandlers) -> None:
        # A parentless menu bar is the one global macOS menu bar, shared by every window.
        bar = QMenuBar(None)
        self.menu_bar = bar
        self.about = self._action(handlers.about, role=Role.AboutRole)
        self.updates = self._action(handlers.check_for_updates, role=Role.ApplicationSpecificRole)
        self.close_window = self._action(_active_window("close"), Key.Close)
        self.undo = self._action(_focused("undo"), Key.Undo)
        self.redo = self._action(_focused("redo"), Key.Redo)
        self.cut = self._action(_focused("cut"), Key.Cut)
        self.copy = self._action(_focused("copy"), Key.Copy)
        self.paste = self._action(_focused("paste"), Key.Paste)
        self.select_all = self._action(_focused("selectAll"), Key.SelectAll)
        self.minimize = self._action(_active_window("showMinimized"), QKeySequence("Ctrl+M"))
        self.zoom = self._action(_zoom)
        self.website = self._action(lambda: QDesktopServices.openUrl(QUrl(WEBSITE_URL)))
        self.file_menu = self._menu(bar, self.about, self.updates, self.settings, None,
                                    self.new_analysis, self.find, None, self.close_window)
        self.edit_menu = self._menu(bar, self.undo, self.redo, None, self.cut, self.copy, self.paste, self.select_all)
        self.window_menu = self._menu(bar, self.minimize, self.zoom)
        self.help_menu = self._menu(bar, self.website)

    def _menu(self, bar: QMenuBar, *actions: QAction | None) -> QMenu:
        menu = bar.addMenu("")
        for action in actions:
            if action is None:
                menu.addSeparator()
            else:
                menu.addAction(action)
        return menu

    def retranslate_ui(self) -> None:
        self.settings.setText(self.tr("Settings…"))
        self.new_analysis.setText(self.tr("New Analysis"))
        self.find.setText(self.tr("Find Analyses…"))
        if self.menu_bar is None:
            return
        self.file_menu.setTitle(self.tr("File"))
        self.edit_menu.setTitle(self.tr("Edit"))
        self.window_menu.setTitle(self.tr("Window"))
        self.help_menu.setTitle(self.tr("Help"))
        self.about.setText(self.tr("About Xenix"))
        self.updates.setText(self.tr("Check for Updates…"))
        self.close_window.setText(self.tr("Close Window"))
        self.undo.setText(self.tr("Undo"))
        self.redo.setText(self.tr("Redo"))
        self.cut.setText(self.tr("Cut"))
        self.copy.setText(self.tr("Copy"))
        self.paste.setText(self.tr("Paste"))
        self.select_all.setText(self.tr("Select All"))
        self.minimize.setText(self.tr("Minimize"))
        self.zoom.setText(self.tr("Zoom"))
        self.website.setText(self.tr("Xenix Website"))

    def shutdown(self) -> None:
        if self.menu_bar is not None:
            self.menu_bar.deleteLater()
            self.menu_bar = None
