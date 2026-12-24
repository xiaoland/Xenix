from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QGridLayout, QKeySequenceEdit, QLabel, QLineEdit, QPushButton, QWidget

from ..conversation.shortcuts import ConversationShortcuts, PORTABLE
from ..design import style_button, style_input, style_text
from ..semantic_identity import identify


class ShortcutSettingsEditor(QWidget):
    CONTROL_WIDTH = 164

    def __init__(self, shortcuts: ConversationShortcuts) -> None:
        super().__init__()
        self._send_label = QLabel()
        self._steer_label = QLabel()
        self._voice_label = QLabel()
        self.send_editor = QKeySequenceEdit(QKeySequence.fromString(shortcuts.send, PORTABLE))
        self.steer_editor = QKeySequenceEdit(QKeySequence.fromString(shortcuts.steer, PORTABLE))
        self.voice_editor = QKeySequenceEdit(QKeySequence.fromString(shortcuts.voice, PORTABLE))
        self._title = QLabel()
        style_text(self._title, "heading")
        self.defaults = identify(QPushButton(), "settings.shortcuts.defaults")
        style_button(self.defaults, "quiet", compact=True)
        self.defaults.setAutoDefault(False)
        self.defaults.clicked.connect(self._restore_defaults)
        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setVerticalSpacing(14)
        layout.setRowMinimumHeight(0, self.defaults.sizeHint().height())
        layout.setColumnStretch(0, 1)
        layout.addWidget(self._title, 0, 0)
        layout.addWidget(self.defaults, 0, 1, Qt.AlignmentFlag.AlignRight)
        for row, label, editor, identifier in (
            (1, self._send_label, self.send_editor, "settings.shortcuts.send"),
            (2, self._steer_label, self.steer_editor, "settings.shortcuts.steer"),
            (3, self._voice_label, self.voice_editor, "settings.shortcuts.voice"),
        ):
            editor.setMaximumSequenceLength(1)
            style_input(editor)
            label.setBuddy(editor)
            identify(editor, identifier)
            editor.setFixedWidth(self.CONTROL_WIDTH)
            field = editor.findChild(QLineEdit)
            if field is not None:
                field.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(label, row, 0)
            layout.addWidget(editor, row, 1)
        self.retranslate_ui()

    def _restore_defaults(self) -> None:
        defaults = ConversationShortcuts()
        self.send_editor.setKeySequence(QKeySequence.fromString(defaults.send, PORTABLE))
        self.steer_editor.setKeySequence(QKeySequence.fromString(defaults.steer, PORTABLE))
        self.voice_editor.setKeySequence(QKeySequence.fromString(defaults.voice, PORTABLE))

    def current_settings(self) -> ConversationShortcuts:
        return ConversationShortcuts(
            send=self.send_editor.keySequence().toString(PORTABLE),
            steer=self.steer_editor.keySequence().toString(PORTABLE),
            voice=self.voice_editor.keySequence().toString(PORTABLE),
        )

    def retranslate_ui(self) -> None:
        self._title.setText(QCoreApplication.translate("SettingsDialog", "Keyboard Shortcuts"))
        self.defaults.setText(self.tr("Restore defaults"))
        self._send_label.setText(self.tr("Send or queue a message"))
        self._steer_label.setText(self.tr("Steer the conversation"))
        self._voice_label.setText(self.tr("Voice input, tap or hold"))
        # Qt caches the native key names separately from the shortcuts being edited.
        for editor in (self.send_editor, self.steer_editor, self.voice_editor):
            editor.setKeySequence(editor.keySequence())

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)
