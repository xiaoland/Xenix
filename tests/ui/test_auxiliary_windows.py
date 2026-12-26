from __future__ import annotations

from collections.abc import Callable

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Signal
from PySide6.QtWidgets import QWidget
from pytestqt.qtbot import QtBot

from xenix.ui.settings import SettingsTab
from xenix.ui.windows.auxiliary import AuxiliaryWindowCoordinator


class _SettingsWindow(QWidget):
    agent_settings_saved = Signal()
    interactive_answers_changed = Signal()
    software_update_requested = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.tabs: list[SettingsTab] = []
        self.about_calls = 0
        self.shutdown_calls = 0
        self.update_active: list[bool] = []
        self.retranslate_calls = 0
        self.language_change_calls = 0

    def show_tab(self, tab: SettingsTab) -> None:
        self.tabs.append(tab)

    def open_about(self) -> None:
        self.about_calls += 1

    def set_update_operation_active(self, active: bool) -> None:
        self.update_active.append(active)

    def shutdown(self) -> None:
        self.shutdown_calls += 1

    def retranslate_ui(self) -> None:
        self.retranslate_calls += 1

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.language_change_calls += 1
        super().changeEvent(event)


class _KnowledgeWindow(QWidget):
    def __init__(self, parent: QWidget, open_settings: Callable[[], None]) -> None:
        super().__init__(parent)
        self.open_settings = open_settings
        self.shutdown_calls = 0
        self.retranslate_calls = 0
        self.language_change_calls = 0

    def shutdown(self) -> None:
        self.shutdown_calls += 1

    def retranslate_ui(self) -> None:
        self.retranslate_calls += 1

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.language_change_calls += 1
        super().changeEvent(event)


class _UpdateController(QWidget):
    operation_active_changed = Signal(bool)

    def __init__(self, *, can_auto_check: bool = False) -> None:
        super().__init__()
        self.can_auto_check = can_auto_check
        self.active = False
        self.request_calls = 0
        self.auto_check_calls = 0
        self.retranslate_calls = 0
        self.shutdown_calls = 0

    def request_update(self) -> None:
        self.request_calls += 1

    def start_background_check(self) -> None:
        self.auto_check_calls += 1

    def retranslate_ui(self) -> None:
        self.retranslate_calls += 1

    def shutdown(self) -> None:
        self.shutdown_calls += 1


class _Windows:
    def __init__(self) -> None:
        self.settings: list[_SettingsWindow] = []
        self.knowledge: list[_KnowledgeWindow] = []

    def make_settings(self, parent: QWidget) -> _SettingsWindow:
        dialog = _SettingsWindow(parent)
        self.settings.append(dialog)
        return dialog

    def make_knowledge(self, parent: QWidget, open_settings: Callable[[], None]) -> _KnowledgeWindow:
        dialog = _KnowledgeWindow(parent, open_settings)
        self.knowledge.append(dialog)
        return dialog


def test_lazily_creates_windows_wires_updates_and_preserves_parent(qtbot: QtBot) -> None:
    owner = QWidget()
    qtbot.addWidget(owner)
    windows = _Windows()
    update = _UpdateController()
    coordinator = AuxiliaryWindowCoordinator(
        owner,
        settings_factory=windows.make_settings,
        knowledge_factory=windows.make_knowledge,
        update_controller=update,
    )
    saved: list[None] = []
    coordinator.settings_saved.connect(lambda: saved.append(None))

    coordinator.show_settings()
    coordinator.show_settings(tab=SettingsTab.KNOWLEDGE_BASE)
    coordinator.show_knowledge()

    assert len(windows.settings) == 1
    assert windows.settings[0].parent() is owner
    assert windows.settings[0].tabs == [SettingsTab.AI, SettingsTab.KNOWLEDGE_BASE]
    assert windows.settings[0].update_active == [False]
    assert len(windows.knowledge) == 1
    assert windows.knowledge[0].parent() is owner
    windows.settings[0].agent_settings_saved.emit()
    windows.settings[0].software_update_requested.emit()
    assert saved == [None]
    assert update.request_calls == 1

    windows.knowledge[0].open_settings()
    assert windows.settings[0].tabs[-1] is SettingsTab.KNOWLEDGE_BASE


def test_retranslate_shutdown_and_post_shutdown_requests_are_safe(qtbot: QtBot) -> None:
    owner = QWidget()
    qtbot.addWidget(owner)
    windows = _Windows()
    update = _UpdateController()
    coordinator = AuxiliaryWindowCoordinator(
        owner,
        settings_factory=windows.make_settings,
        knowledge_factory=windows.make_knowledge,
        update_controller=update,
    )
    coordinator.show_settings()
    coordinator.show_knowledge()
    coordinator.retranslate_ui()
    coordinator.shutdown()
    coordinator.shutdown()
    coordinator.show_settings()
    coordinator.show_knowledge()

    assert windows.settings[0].retranslate_calls == 1
    assert windows.knowledge[0].retranslate_calls == 1
    assert update.retranslate_calls == 1
    assert windows.settings[0].shutdown_calls == 1
    assert windows.knowledge[0].shutdown_calls == 1
    assert update.shutdown_calls == 1
    update.operation_active_changed.emit(True)
    assert windows.settings[0].update_active == [False]
    assert len(windows.settings) == len(windows.knowledge) == 1


def test_language_change_reaches_visible_parented_windows(qtbot: QtBot) -> None:
    owner = QWidget()
    qtbot.addWidget(owner)
    windows = _Windows()
    coordinator = AuxiliaryWindowCoordinator(
        owner,
        settings_factory=windows.make_settings,
        knowledge_factory=windows.make_knowledge,
    )
    owner.show()
    coordinator.show_settings()
    coordinator.show_knowledge()

    QCoreApplication.sendEvent(owner, QEvent(QEvent.Type.LanguageChange))

    assert windows.settings[0].language_change_calls == 1
    assert windows.knowledge[0].language_change_calls == 1


def test_auto_check_is_coordinator_owned_and_stops_on_shutdown(qtbot: QtBot) -> None:
    owner = QWidget()
    qtbot.addWidget(owner)
    update = _UpdateController(can_auto_check=True)
    coordinator = AuxiliaryWindowCoordinator(
        owner,
        settings_factory=_SettingsWindow,
        knowledge_factory=None,
        update_controller=update,
    )

    qtbot.waitUntil(lambda: update.auto_check_calls == 1, timeout=2_000)
    coordinator.shutdown()
    assert update.auto_check_calls == 1


def test_menu_opens_about_alone_and_explains_builds_without_updates(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    owner = QWidget()
    qtbot.addWidget(owner)
    windows = _Windows()
    messages: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "xenix.ui.windows.auxiliary.show_message",
        lambda tone, parent, title, text: messages.append((tone, text)),
    )
    coordinator = AuxiliaryWindowCoordinator(
        owner,
        settings_factory=windows.make_settings,
        knowledge_factory=None,
    )
    coordinator.show_about()
    assert windows.settings[0].about_calls == 1 and windows.settings[0].tabs == [] and not windows.settings[0].isVisible()
    coordinator.check_for_updates()
    windows.settings[0].software_update_requested.emit()
    assert messages == [("info", "Updates are unavailable in this build.")] * 2
