from __future__ import annotations

import pytest
from PySide6.QtWidgets import QDialog, QInputDialog, QLineEdit, QMessageBox, QWidget

from xenix.i18n import TranslationManager
from xenix.ui.dialogs import confirm_action, confirmation_dialog, prompt_text


def test_destructive_confirmation_defaults_to_dismissal(qtbot, monkeypatch):
    parent = QWidget()
    qtbot.addWidget(parent)

    def dismiss(box: QMessageBox) -> int:
        buttons = QMessageBox.StandardButton
        assert box.standardButtons() == buttons.Yes | buttons.Cancel
        assert box.defaultButton() is box.button(buttons.Cancel)
        return buttons.Cancel.value

    monkeypatch.setattr(QMessageBox, "exec", dismiss)
    assert not confirm_action(parent, "Edit message", "Replace the later messages?", destructive=True, cancel_button=True)


def test_text_prompt_preserves_selection_and_password_mode(qtbot, monkeypatch):
    parent = QWidget()
    qtbot.addWidget(parent)

    def accept(dialog: QInputDialog) -> int:
        dialog.show()
        editor = dialog.findChild(QLineEdit)
        assert editor.echoMode() == QLineEdit.EchoMode.Password
        assert editor.selectedText() == "preset"
        editor.setText("changed")
        return QDialog.DialogCode.Accepted.value

    monkeypatch.setattr(QInputDialog, "exec", accept)
    assert prompt_text(parent, "Password", "Enter password", QLineEdit.EchoMode.Password, text="preset") == (
        "changed", True,
    )


@pytest.mark.parametrize(("locale", "text"), [("zh_CN", "取消"), ("zh_TW", "取消"), ("ja_JP", "キャンセル")])
def test_dialog_standard_buttons_follow_the_application_language(qapp, app_paths, qtbot, locale, text):
    manager = TranslationManager(qapp, app_paths)
    cancel = QMessageBox.StandardButton.Cancel
    manager.set_locale(locale, persist=False)
    try:
        localized = confirmation_dialog(None, "编辑消息", "继续吗？", cancel_button=True)
        qtbot.addWidget(localized)
        assert text in localized.button(cancel).text()
    finally:
        manager.set_locale("en_US", persist=False)
    english = confirmation_dialog(None, "Edit message", "Continue?", cancel_button=True)
    qtbot.addWidget(english)
    assert english.button(cancel).text().replace("&", "") == "Cancel"
