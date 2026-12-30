from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QComboBox, QGridLayout, QKeySequenceEdit, QLabel, QLineEdit, QPushButton, QWidget

from ..conversation.shortcuts import ConversationShortcuts, PORTABLE
from ..design import new_combo, style_button, style_input, style_text
from ..semantic_identity import identify


class ShortcutSettingsEditor(QWidget):
    CONTROL_WIDTH = 164

    def __init__(self, shortcuts: ConversationShortcuts) -> None:
        super().__init__()
        self._working_label = QLabel()
        self.working_send: QComboBox = identify(new_combo(), "settings.shortcuts.working-send")
        self.working_send.addItem("", "queue")
        self.working_send.addItem("", "steer")
        self.working_send.setCurrentIndex(self.working_send.findData(shortcuts.working_send))
        self.working_send.currentIndexChanged.connect(self._sync_alternate_label)
        self._working_label.setBuddy(self.working_send)
        self._send_label = QLabel()
        self._alternate_label = QLabel()
        self._voice_label = QLabel()
        self.send_editor = QKeySequenceEdit(QKeySequence.fromString(shortcuts.send, PORTABLE))
        self.alternate_editor = QKeySequenceEdit(QKeySequence.fromString(shortcuts.alternate, PORTABLE))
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
        layout.addWidget(self._working_label, 1, 0)
        self.working_send.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        layout.addWidget(self.working_send, 1, 1, Qt.AlignmentFlag.AlignRight)
        for row, label, editor, identifier in (
            (2, self._send_label, self.send_editor, "settings.shortcuts.send"),
            (3, self._alternate_label, self.alternate_editor, "settings.shortcuts.alternate"),
            (4, self._voice_label, self.voice_editor, "settings.shortcuts.voice"),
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
            layout.addWidget(editor, row, 1, Qt.AlignmentFlag.AlignRight)
        self.retranslate_ui()

    def _restore_defaults(self) -> None:
        defaults = ConversationShortcuts()
        self.send_editor.setKeySequence(QKeySequence.fromString(defaults.send, PORTABLE))
        self.alternate_editor.setKeySequence(QKeySequence.fromString(defaults.alternate, PORTABLE))
        self.working_send.setCurrentIndex(self.working_send.findData(defaults.working_send))
        self.voice_editor.setKeySequence(QKeySequence.fromString(defaults.voice, PORTABLE))

    def current_settings(self) -> ConversationShortcuts:
        return ConversationShortcuts(
            send=self.send_editor.keySequence().toString(PORTABLE),
            alternate=self.alternate_editor.keySequence().toString(PORTABLE),
            working_send=self.working_send.currentData(),
            voice=self.voice_editor.keySequence().toString(PORTABLE),
        )

    def retranslate_ui(self) -> None:
        self._title.setText(QCoreApplication.translate("SettingsDialog", "Keyboard Shortcuts"))
        self.defaults.setText(self.tr("Restore defaults"))
        self._working_label.setText(self.tr("Send while Xenix is answering"))
        self.working_send.setItemText(0, self.tr("Queue after the answer"))
        self.working_send.setItemText(1, self.tr("Steer the answer"))
        self._send_label.setText(self.tr("Send"))
        self._sync_alternate_label()
        self._voice_label.setText(self.tr("Voice input, tap or hold"))
        # Qt caches the native key names separately from the shortcuts being edited.
        for editor in (self.send_editor, self.alternate_editor, self.voice_editor):
            editor.setKeySequence(editor.keySequence())

    def _sync_alternate_label(self) -> None:
        # The second key does whichever way Send does not.
        if self.working_send.currentData() == "steer":
            self._alternate_label.setText(self.tr("Queue instead while answering"))
        else:
            self._alternate_label.setText(self.tr("Steer instead while answering"))

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)
