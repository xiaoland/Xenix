from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QLineEdit, QWidget

from xenix.ui import app_menu

NAMES = ("settings", "about", "check_for_updates", "new_analysis", "find")


def _commands(qtbot, monkeypatch, *, macos: bool) -> tuple[app_menu.AppCommands, QWidget, list[str]]:
    monkeypatch.setattr(app_menu, "MACOS", macos)
    window = QWidget()
    qtbot.addWidget(window)
    calls: list[str] = []
    handlers = app_menu.AppCommandHandlers(**{name: (lambda name=name: calls.append(name)) for name in NAMES})
    return app_menu.AppCommands(window, handlers), window, calls


def test_windows_keeps_a_menu_less_window_with_working_shortcuts(qtbot, monkeypatch):
    commands, window, calls = _commands(qtbot, monkeypatch, macos=False)
    assert commands.menu_bar is None
    assert commands.settings.shortcut() == QKeySequence("Ctrl+,")
    assert commands.new_analysis.shortcut() == QKeySequence(QKeySequence.StandardKey.New)
    assert commands.find.shortcut() == QKeySequence("Ctrl+K")
    for action in window.actions():
        action.trigger()
    assert calls == ["settings", "new_analysis", "find"]


def test_macos_menu_bar_follows_the_platform_layout(qtbot, monkeypatch):
    commands, window, calls = _commands(qtbot, monkeypatch, macos=True)
    bar = commands.menu_bar
    assert bar is not None and bar.parent() is None
    assert [action.text() for action in bar.actions()] == ["File", "Edit", "Window", "Help"]
    role = QAction.MenuRole
    assert commands.settings.menuRole() == role.PreferencesRole
    assert commands.settings.shortcut() == QKeySequence(QKeySequence.StandardKey.Preferences)
    assert commands.about.menuRole() == role.AboutRole
    assert commands.updates.menuRole() == role.ApplicationSpecificRole
    assert commands.close_window.shortcut() == QKeySequence(QKeySequence.StandardKey.Close)
    commands.about.trigger()
    commands.updates.trigger()
    commands.settings.trigger()
    assert calls == ["about", "check_for_updates", "settings"]
    commands.shutdown()
    assert commands.menu_bar is None


def test_macos_edit_menu_acts_on_the_focused_field(qtbot, monkeypatch):
    commands, window, _calls = _commands(qtbot, monkeypatch, macos=True)
    field = QLineEdit("weekly sales", window)
    monkeypatch.setattr(app_menu.QApplication, "focusWidget", staticmethod(lambda: field))
    commands.select_all.trigger()
    assert field.selectedText() == "weekly sales"
    commands.cut.trigger()
    assert field.text() == ""
    commands.undo.trigger()
    assert field.text() == "weekly sales"
    commands.shutdown()
