"""Shared Qt dialogs for application-owned confirmations, prompts, and progress."""

from __future__ import annotations

import sys
from typing import Literal

from PySide6.QtWidgets import (
    QDialog,
    QInputDialog,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QProgressDialog,
    QWidget,
)

from .design import style_input, style_progress_bar

MessageTone = Literal["info", "warning", "error"]

_MESSAGE_ICONS = {
    "info": QMessageBox.Icon.Information,
    "warning": QMessageBox.Icon.Warning,
    "error": QMessageBox.Icon.Critical,
}


def _native_text(box: QMessageBox, title: str, text: str) -> None:
    # macOS alerts have no title bar text: the title becomes the bold message and the text its explanation.
    if sys.platform == "darwin" and title:
        box.setText(title)
        box.setInformativeText(text)


def show_message(
    tone: MessageTone, parent: QWidget | None, title: str, text: str, *, details: str | None = None,
) -> None:
    box = QMessageBox(_MESSAGE_ICONS[tone], title, text, QMessageBox.StandardButton.Ok, parent)
    _native_text(box, title, text)
    if details is not None:
        box.setDetailedText(details)
    box.exec()


def confirm_action(
    parent: QWidget, title: str, text: str, *, destructive: bool = False, cancel_button: bool = False,
) -> bool:
    return confirmation_dialog(parent, title, text, destructive=destructive, cancel_button=cancel_button).exec() == (
        QMessageBox.StandardButton.Yes
    )


def confirmation_dialog(
    parent: QWidget | None, title: str, text: str, *, destructive: bool = False, cancel_button: bool = False,
) -> QMessageBox:
    yes = QMessageBox.StandardButton.Yes
    dismissal = QMessageBox.StandardButton.Cancel if cancel_button else QMessageBox.StandardButton.No
    box = QMessageBox(QMessageBox.Icon.Question, title, text, yes | dismissal, parent)
    _native_text(box, title, text)
    box.setDefaultButton(dismissal if destructive else yes)
    return box


def prompt_text(
    parent: QWidget, title: str, label: str, echo: QLineEdit.EchoMode = QLineEdit.EchoMode.Normal, *, text: str = "",
) -> tuple[str, bool]:
    dialog = QInputDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setLabelText(label)
    dialog.setInputMode(QInputDialog.InputMode.TextInput)
    dialog.setTextEchoMode(echo)
    dialog.setTextValue(text)
    # QInputDialog builds its editor on first sizing; give it the same field look as the rest of the app.
    dialog.sizeHint()
    style_input(dialog.findChild(QLineEdit))
    if dialog.exec() == QDialog.DialogCode.Accepted:
        return dialog.textValue(), True
    return "", False


def style_progress_dialog(dialog: QProgressDialog) -> None:
    style_progress_bar(dialog.findChild(QProgressBar))
