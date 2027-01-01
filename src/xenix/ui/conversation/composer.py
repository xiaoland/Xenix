"""Chat composer: input, attachments, and submission intent.

``ChatComposer`` owns the composer state machine (draft text, attachment set and
their per-file status, running/preparing/step-confirmation flags, model choice)
and emits intents as signals.  It never reaches into the timeline or the shell.
"""

from __future__ import annotations

from functools import partial
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QKeySequence, QShortcut, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...services.ai_providers import ModelDisplay
from ...services.transcription import MAX_TERM_LENGTH
from ..design import COLORS, GEOMETRY, style_button, style_panel, new_combo, fit_combo
from ..icons import attach_file_icon, icon, spinner_icon
from ..semantic_identity import identify
from ..voice.bar import VoiceBar
from .presentation import (
    SUPPORTED_DATASET_SUFFIXES,
    ComposerAttachmentState,
    ComposerAttachmentStatus,
)
from .composer_attachments import ComposerAttachments
from .composer_drop import ComposerDrop
from .composer_models import ComposerModels
from .step_confirmation import StepConfirmation
from .shortcuts import ConversationShortcuts
from .widgets import AutoGrowingTextEdit


_COMPOSER_HORIZONTAL_PADDING = 10


def _units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


class ChatComposer(QWidget):
    message_submitted = Signal(str, list, str)
    steering_submitted = Signal(str, list, str)
    files_attached = Signal(list)
    attachment_removed = Signal(str)
    stop_requested = Signal()
    step_budget_continue_requested = Signal()
    step_budget_stop_requested = Signal()
    model_selected = Signal(str)
    data_requested = Signal()
    attachment_menu_opening = Signal()
    project_selected = Signal(object)
    voice_requested = Signal()
    vocabulary_term_added = Signal(str)

    def __init__(self, parent: QWidget | None = None, *, fixed_model: str | None = None) -> None:
        super().__init__(parent)
        self._running = False
        self._preparing_submission = False
        self._send_when_ready = False
        self._awaiting_step_confirmation = False
        self._workspace_mode = False
        self._wrap_draft_controls = False
        self._voice_active = False
        self._voice_enabled = False
        self._voice_shortcut = ""

        composer_layout = self._build_panel()
        self._build_attachment_controls()
        self._build_draft_controls(fixed_model)
        self._confirmation = StepConfirmation()
        self._confirmation.continue_requested.connect(self.step_budget_continue_requested)
        self._confirmation.stop_requested.connect(self.step_budget_stop_requested)
        self._layout_panel(composer_layout)
        self._build_shell()

    def _build_shell(self) -> None:
        self._composer_shell = QWidget()
        self._composer_shell.setObjectName("chatComposerShell")
        composer_shell_layout = QVBoxLayout(self._composer_shell)
        composer_shell_layout.setObjectName("chatComposerShellLayout")
        composer_shell_layout.setContentsMargins(0, 0, 0, 0)
        composer_shell_layout.setSpacing(6)
        composer_shell_layout.addWidget(self._attachment_bar)
        composer_shell_layout.addWidget(self._composer, 1)

        self._drop = ComposerDrop(
            self._composer_shell,
            (self, self._composer, self._attachment_bar, self._attach_button, self._editor,
             self._editor.viewport(), self._models.widget, self._send_button),
            can_drop=lambda: not self._preparing_submission and not self._awaiting_step_confirmation,
            add_files=self.add_local_files,
            layout_controls=self._layout_draft_controls,
        )

        root = QVBoxLayout(self)
        root.setObjectName("chatComposerRootLayout")
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._composer_shell, 0)

        self.retranslate_ui()

    def _build_panel(self) -> QVBoxLayout:
        self._composer = QFrame()
        self._composer.setObjectName("chatComposer")
        self._composer.setFrameShape(QFrame.StyledPanel)
        style_panel(self._composer)
        self._composer.setStyleSheet(self._composer.styleSheet() + f"""
            QFrame#chatComposer[editorFocused="true"] {{ border-color: {COLORS.control_border}; }}
        """)
        composer_layout = QVBoxLayout(self._composer)
        composer_layout.setObjectName("chatComposerLayout")
        composer_layout.setContentsMargins(
            _COMPOSER_HORIZONTAL_PADDING, GEOMETRY.content_gap, _COMPOSER_HORIZONTAL_PADDING, 8,
        )
        composer_layout.setSpacing(7)
        return composer_layout

    def _build_attachment_controls(self) -> None:
        self._attachment_bar = ComposerAttachments()
        self._attachment_bar.files_attached.connect(self.files_attached)
        self._attachment_bar.removed.connect(self.attachment_removed)
        self._attachment_bar.changed.connect(self._sync_attachment_controls)
        self._attach_button = QPushButton()
        identify(self._attach_button, "chat.composer.attach-files")
        self._attach_button.setObjectName("attachButton")
        self._attach_button.setFixedSize(34, 34)
        self._attach_button.setIcon(attach_file_icon())
        self._attach_button.setIconSize(QSize(16, 16))
        self._attach_button.setToolTip(self.tr("Attach files"))
        style_button(self._attach_button, "quiet", compact=True)
        self._attach_button.clicked.connect(self._choose_attachment)
        self._attachments_menu = QMenu(self._attach_button)
        self._add_files_action = self._attachments_menu.addAction("")
        self._add_files_action.triggered.connect(self._choose_files)
        self._choose_data_action = self._attachments_menu.addAction("")
        self._choose_data_action.setObjectName("workbenchAttachRegisteredData")
        self._choose_data_action.triggered.connect(self.data_requested)

    def _build_draft_controls(self, fixed_model: str | None) -> None:
        self._editor = AutoGrowingTextEdit(max_lines=6)
        identify(self._editor, "chat.composer.editor")
        self._editor.setObjectName("chatComposerEditor")
        self._editor.setFrameShape(QFrame.Shape.NoFrame)
        # The editor sits inside the composer panel: no field chrome, only the field's text inset.
        self._editor.setStyleSheet(f"""
            QPlainTextEdit {{
                background: transparent;
                border: 1px solid transparent;
                padding: 1px {GEOMETRY.control_gap + 1}px {GEOMETRY.micro_gap + 1}px;
            }}
        """)
        self._editor.focus_changed.connect(self._show_editor_focus)
        self._editor.submit_requested.connect(partial(self._submit_draft, alternate=False))
        self._editor.alternate_requested.connect(partial(self._submit_draft, alternate=True))
        self._editor.attachment_paths_pasted.connect(self.add_local_files)
        self._editor.textChanged.connect(self._sync_composer_controls_enabled)
        self._editor.textChanged.connect(self._keep_edited_reply)

        self._project_picker = new_combo(compact=True)
        self._project_picker.setFixedHeight(34)
        self._project_picker.setIconSize(QSize(15, 15))
        self._project_picker.currentTextChanged.connect(self._project_picker.setToolTip)
        self._project_picker.currentIndexChanged.connect(
            lambda _index: self.project_selected.emit(self._project_picker.currentData())
        )
        self._project_picker.hide()
        identify(self._project_picker, "workbench.composer.project-picker")

        self._models = ComposerModels(self, fixed_model)
        self._models.selected.connect(self.model_selected.emit)

        self._voice_button = identify(QPushButton(), "chat.composer.voice")
        self._voice_button.setFixedSize(34, 34)
        self._voice_button.setIcon(icon("ph.microphone"))
        self._voice_button.setIconSize(QSize(18, 18))
        style_button(self._voice_button, "tonal", compact=True)
        self._voice_button.clicked.connect(self.voice_requested)
        self._voice_button.hide()
        self._voice_bar = VoiceBar()
        self._voice_bar.hide()
        self._voice_escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._voice_escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._voice_escape.setEnabled(False)
        self._voice_escape.activated.connect(self._voice_bar.cancel_requested)
        self._editor.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._editor.customContextMenuRequested.connect(self._show_editor_menu)

        self._send_button = QPushButton()
        identify(self._send_button, "chat.composer.send-or-stop")
        self._send_button.setObjectName("sendButton")
        self._send_button.setMinimumWidth(76)
        self._send_button.setFixedHeight(34)
        style_button(self._send_button, "primary")
        self._send_button.clicked.connect(self._handle_button_clicked)
        self.set_conversation_shortcuts(ConversationShortcuts())

    def _layout_panel(self, composer_layout: QVBoxLayout) -> None:
        self._composer_controls_row = QGridLayout()
        self._composer_controls_row.setObjectName("chatComposerControlsRow")
        self._composer_controls_row.setContentsMargins(0, 0, 0, 0)
        self._composer_controls_row.setSpacing(8)
        self._draft_controls = QWidget()
        draft_layout = QHBoxLayout(self._draft_controls)
        draft_layout.setContentsMargins(0, 0, 0, 0)
        draft_layout.setSpacing(8)
        draft_layout.addWidget(self._attach_button)
        draft_layout.addWidget(self._project_picker)
        self._send_controls = QWidget()
        send_layout = QHBoxLayout(self._send_controls)
        send_layout.setContentsMargins(0, 0, 0, 0)
        send_layout.setSpacing(8)
        send_layout.addWidget(self._models.widget)
        send_layout.addWidget(self._voice_button)
        send_layout.addWidget(self._send_button)
        self._composer_controls_row.setColumnStretch(1, 1)
        self._composer_controls_row.addWidget(self._draft_controls, 0, 0, Qt.AlignmentFlag.AlignLeft)
        self._composer_controls_row.addWidget(self._send_controls, 0, 2, Qt.AlignmentFlag.AlignRight)

        self._composer_controls_row.addWidget(self._voice_bar, 2, 0, 1, 3)

        composer_layout.addWidget(self._confirmation)
        composer_layout.addWidget(self._editor)
        composer_layout.addLayout(self._composer_controls_row)

    def _show_editor_focus(self, focused: bool) -> None:
        # The whole composer reads as the field, so its outline darkens while the editor has focus.
        self._composer.setProperty("editorFocused", focused)
        self._composer.style().unpolish(self._composer)
        self._composer.style().polish(self._composer)

    def retranslate_ui(self) -> None:
        self._editor.setPlaceholderText(self.tr("Message Xenix"))
        self._editor.setAccessibleName(self.tr("Message Xenix"))
        self._retranslate_attachment_button()
        self._add_files_action.setText(self.tr("Add files…"))
        self._choose_data_action.setText(self.tr("Select registered data"))
        self._project_picker.setAccessibleName(self.tr("Project for this analysis"))
        self._models.retranslate()
        self._confirmation.continue_button.setText(self.tr("Continue"))
        self._confirmation.stop_button.setText(self.tr("Stop"))
        self._drop.retranslate(
            self.tr("Drop files to attach"), self.tr("Release here to add them to the next message"),
        )
        self._sync_send_button_text()
        self._sync_voice_text()

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)

    def set_workspace_context(self, projects: dict[int, str], *, selected: int | None, draft: bool) -> None:
        no_project = self.tr("No project")
        with QSignalBlocker(self._project_picker):
            self._project_picker.clear()
            self._project_picker.addItem(icon("ph.chat-circle"), no_project, None)
            for project_id, name in projects.items():
                self._project_picker.addItem(icon("ph.folder-simple"), name, project_id)
                self._project_picker.setItemData(
                    self._project_picker.count() - 1, name, Qt.ItemDataRole.ToolTipRole,
                )
            if selected is not None:
                self._project_picker.setCurrentIndex(max(0, self._project_picker.findData(selected)))
        fit_combo(self._project_picker, 132, 176)
        self._project_picker.setToolTip(self._project_picker.currentText())
        self._project_picker.setVisible(draft and bool(projects))
        self._layout_draft_controls()
        if not self._workspace_mode:
            self._workspace_mode = True
            self._retranslate_attachment_button()

    def set_registered_data_available(self, available: bool) -> None:
        self._choose_data_action.setVisible(available)

    def _retranslate_attachment_button(self) -> None:
        label = self.tr("Attachments") if self._workspace_mode else self.tr("Attach files")
        self._attach_button.setToolTip(label)
        self._attach_button.setAccessibleName(label)

    def attach_dataset(self, key: str, title: str) -> None:
        if self._editor.isEnabled():
            self._attachment_bar.attach_dataset(key, title)

    def restore_draft(self, text: str, states: tuple[ComposerAttachmentState, ...]) -> None:
        self._preparing_submission = False
        self._attachment_bar.restore(states)
        self._editor.setPlainText(text)
        # Continue where the draft ends, whether by typing or speaking.
        self._editor.moveCursor(QTextCursor.MoveOperation.End)

    def set_running(self, running: bool) -> None:
        self._running = running
        if running:
            self._preparing_submission = False
            self._drop.hide()
            self.clear_step_confirmation()
        self._attachment_bar.set_editable(not self._preparing_submission)
        self._sync_send_button_text()
        self._sync_composer_controls_enabled()

    def set_conversation_shortcuts(self, shortcuts: ConversationShortcuts) -> None:
        self._editor.set_conversation_shortcuts(shortcuts)
        def native(text: str) -> str:
            # Stored shortcuts use portable text; macOS shows Ctrl as the Command symbol.
            sequence = QKeySequence.fromString(text, QKeySequence.SequenceFormat.PortableText)
            return sequence.toString(QKeySequence.SequenceFormat.NativeText)

        self._shortcuts = shortcuts
        self._send_key_text = native(shortcuts.send)
        self._alternate_key_text = native(shortcuts.alternate)
        self._voice_shortcut = native(shortcuts.voice)
        self._sync_voice_text()
        self._sync_send_button_text()

    def _sync_voice_text(self) -> None:
        self._voice_button.setAccessibleName(self.tr("Voice input"))
        self._voice_button.setToolTip(
            self.tr("Speak instead of typing. Press {shortcut}, or hold it while you talk.").format(
                shortcut=self._voice_shortcut,
            )
        )

    @property
    def voice_bar(self) -> VoiceBar:
        return self._voice_bar

    @property
    def voice_button(self) -> QPushButton:
        return self._voice_button

    @property
    def can_start_voice(self) -> bool:
        return self._editor.isEnabled() and not self._voice_button.isHidden() and self._voice_enabled

    def set_voice_available(self, available: bool, *, enabled: bool) -> None:
        self._voice_enabled = enabled
        self._voice_button.setVisible(available)
        self._sync_composer_controls_enabled()
        self._layout_draft_controls()

    def set_voice_active(self, active: bool, *, writing: bool = False) -> None:
        """While speaking, the recording controls replace the action row and Enter finishes instead of sending.

        Speech owns the text while it is *writing*, so a stray key can't land in words about to be rewritten.
        """
        self._voice_active = active
        self._editor.setReadOnly(writing)
        self._draft_controls.setHidden(active)
        self._send_controls.setHidden(active)
        self._voice_bar.setVisible(active)
        self._voice_escape.setEnabled(active)

    def draft_around_selection(self) -> tuple[str, str, str]:
        """The draft before, inside, and after the selection."""
        cursor = self._editor.textCursor()
        # Qt counts UTF-16 units.
        units = self._editor.toPlainText().encode("utf-16-le")
        start, end = cursor.selectionStart() * 2, cursor.selectionEnd() * 2
        return units[:start].decode("utf-16-le"), units[start:end].decode("utf-16-le"), units[end:].decode("utf-16-le")

    def write_between(self, before: str, after: str, text: str, tentative: str, tail: str, *, first: bool) -> None:
        """Replace what lies between *before* and *after*. Every write since the first is undone as one edit."""
        cursor = self._editor.textCursor()
        cursor.beginEditBlock() if first else cursor.joinPreviousEditBlock()
        cursor.setPosition(_units(before))
        cursor.setPosition(
            self._editor.document().characterCount() - 1 - _units(after), QTextCursor.MoveMode.KeepAnchor,
        )
        cursor.insertText(text, QTextCharFormat())
        if tentative:
            muted = QTextCharFormat()
            muted.setForeground(QColor(COLORS.muted))
            cursor.insertText(tentative, muted)
        cursor.insertText(tail, QTextCharFormat())
        cursor.endEditBlock()
        self._editor.setTextCursor(cursor)
        self._editor.ensureCursorVisible()

    def _show_editor_menu(self, position: QPoint) -> None:
        menu = self._editor.createStandardContextMenu()
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        term = self._editor.textCursor().selectedText().strip()
        if not self._voice_button.isHidden() and 0 < len(term) <= MAX_TERM_LENGTH and "\u2029" not in term:
            menu.addSeparator()
            menu.addAction(self.tr("Add to voice dictionary")).triggered.connect(
                lambda: self.vocabulary_term_added.emit(term)
            )
        menu.popup(self._editor.viewport().mapToGlobal(position))

    def begin_composer_submission(self, attachment_paths: list[str]) -> None:
        """Lock the captured Composer input while Harness owns its import."""

        self._preparing_submission = True
        self._drop.hide()
        self._attachment_bar.set_editable(False)
        self._attachment_bar.prepare(attachment_paths)
        self._sync_send_button_text()
        self._sync_composer_controls_enabled()

    def acknowledge_composer_submission(self) -> None:
        """Drop only input that has already become a canonical UserMessage."""

        self._editor.clear()
        self._attachment_bar.restore(())
        self._sync_send_button_text()
        self._sync_composer_controls_enabled()

    def abort_composer_submission(self) -> None:
        """Return a pre-append Composer to an editable, retryable state."""

        self._preparing_submission = False
        self._attachment_bar.set_editable(True)
        self._attachment_bar.abort()
        self._sync_send_button_text()
        self._sync_composer_controls_enabled()

    def set_model_options(
        self,
        options: list[tuple[str, str]],
        *,
        selected_fq_model_key: str | None = None,
        details: dict[str, ModelDisplay] | None = None,
    ) -> None:
        if self._models.set_options(options, selected_fq_model_key, details):
            self._sync_composer_controls_enabled()
            self._layout_draft_controls()

    def set_selected_fq_model_key(self, fq_model_key: str | None) -> bool:
        return self._models.select(fq_model_key)

    def selected_fq_model_key(self) -> str:
        return self._models.current_key()

    def _has_draft(self) -> bool:
        return bool(self._editor.toPlainText().strip() or self._attachment_bar.paths)

    def _stops(self) -> bool:
        """While Xenix answers and nothing is written, the one button stops the answer."""
        return self._running and not self._has_draft()

    def _steers(self, *, alternate: bool) -> bool:
        if not self._running:
            return False
        return (self._shortcuts.working_send == "steer") != alternate

    def _sync_send_button_text(self) -> None:
        if not hasattr(self, "_shortcuts"):
            return
        self._send_button.setIcon(QIcon())
        if self._stops():
            action = self.tr("Stop")
            tooltip = self.tr("Stop the answer")
        elif self._running:
            steers = self._steers(alternate=False)
            action = self.tr("Steer") if steers else self.tr("Queue message")
            other = self.tr("queue it instead") if steers else self.tr("steer with it instead")
            tooltip = self.tr("{send}, or {alternate} to {other}").format(
                send=self._send_key_text, alternate=self._alternate_key_text, other=other,
            )
        else:
            action = self.tr("Send")
            tooltip = self._send_key_text
        if not self._preparing_submission and self._attachment_bar.has_pending():
            send_text = ""
            self._send_button.setIcon(spinner_icon())
            self._send_button.setIconSize(QSize(16, 16))
        else:
            send_text = action
        self._send_button.setText(send_text)
        self._send_button.setToolTip(tooltip)
        self._send_button.setAccessibleName(action if send_text else self.tr("Preparing attachments"))

    def show_step_confirmation(self, message: str) -> None:
        self._awaiting_step_confirmation = True
        self._drop.hide()
        self._confirmation.label.setText(message)
        self._confirmation.show()
        self._sync_composer_controls_enabled()

    def clear_step_confirmation(self) -> None:
        self._awaiting_step_confirmation = False
        self._confirmation.label.clear()
        self._confirmation.hide()
        self._sync_composer_controls_enabled()

    # Public seams for tests and narrow consumers ------------------------------

    @property
    def editor(self) -> AutoGrowingTextEdit:
        return self._editor

    @property
    def send_button(self) -> QPushButton:
        return self._send_button

    @property
    def attach_button(self) -> QPushButton:
        return self._attach_button

    @property
    def model_picker(self) -> QComboBox | QLabel:
        return self._models.widget

    @property
    def step_continue_button(self) -> QPushButton:
        return self._confirmation.continue_button

    @property
    def step_stop_button(self) -> QPushButton:
        return self._confirmation.stop_button

    @property
    def attached_files(self) -> list[str]:
        return self._attachment_bar.paths

    @property
    def attachment_states(self) -> dict[str, ComposerAttachmentState]:
        return self._attachment_bar.states

    @property
    def running(self) -> bool:
        return self._running

    def add_local_files(self, paths: list[str], *, notify: bool = True) -> None:
        self._attachment_bar.add_local_files(paths, notify=notify)

    def _layout_draft_controls(self) -> None:
        available = self._composer_shell.width() - 2 * _COMPOSER_HORIZONTAL_PADDING
        required = (
            self._draft_controls.sizeHint().width() + self._send_controls.sizeHint().width()
            + self._composer_controls_row.horizontalSpacing()
        )
        wrap = not self._project_picker.isHidden() and available < required
        if wrap == self._wrap_draft_controls:
            return
        self._wrap_draft_controls = wrap
        self._composer_controls_row.removeWidget(self._send_controls)
        if wrap:
            self._composer_controls_row.addWidget(self._send_controls, 1, 0, 1, 3, Qt.AlignmentFlag.AlignRight)
        else:
            self._composer_controls_row.addWidget(self._send_controls, 0, 2, Qt.AlignmentFlag.AlignRight)

    def _choose_attachment(self) -> None:
        if not self._workspace_mode:
            self._choose_files()
            return
        self.attachment_menu_opening.emit()
        if not self._choose_data_action.isVisible():
            self._choose_files()
            return
        self._attachments_menu.ensurePolished()
        origin = self._attach_button.mapToGlobal(QPoint(0, -self._attachments_menu.sizeHint().height()))
        self._attachments_menu.popup(origin)

    def _choose_files(self) -> None:
        self._attachment_bar.add_local_files(self._pick_data_files())

    def _pick_data_files(self) -> list[str]:
        paths, _selected_filter = QFileDialog.getOpenFileNames(
            self,
            self.tr("Attach files"),
            "",
            self.tr("Data files (*.csv *.xlsx *.xls)"),
        )
        return paths

    def send_with_files(self, text: str) -> bool:
        """Let the user pick data files, then send *text* with them once they are ready.

        A draft the user already typed stays first and waits for their own Send.
        Returns whether any file was picked.
        """

        if not self._editor.isEnabled() or self._editor.isReadOnly():
            return False
        paths = [path for path in self._pick_data_files() if Path(path).suffix.lower() in SUPPORTED_DATASET_SUFFIXES]
        if not paths:
            return False
        draft = self._editor.toPlainText().strip()
        self._editor.setPlainText(f"{draft}\n{text}" if draft else text)
        self._editor.moveCursor(QTextCursor.MoveOperation.End)
        self._send_when_ready = not draft
        self._attachment_bar.add_local_files(paths)
        self._send_ready_reply()
        return True

    def _keep_edited_reply(self) -> None:
        # Once the user edits the reply, sending it is their call.
        self._send_when_ready = False

    def _send_ready_reply(self) -> None:
        if not self._send_when_ready or self._attachment_bar.has_pending():
            return
        self._send_when_ready = False
        # A file that failed to import keeps the message in the composer for the user to fix.
        if not self._attachment_bar.has_unready():
            self._submit_draft(alternate=False)

    def restore_composer(self, text: str, file_paths: list[str]) -> None:
        self._preparing_submission = False
        self._editor.setPlainText(text)
        self._editor.moveCursor(QTextCursor.MoveOperation.End)
        self._attachment_bar.restore(())
        self.add_local_files(file_paths, notify=False)

    def set_attachment_status(
        self, path: str, status: ComposerAttachmentStatus, *, error: str | None = None,
    ) -> None:
        self._attachment_bar.set_attachment_status(path, status, error=error)

    def _sync_attachment_controls(self) -> None:
        self._sync_send_button_text()
        self._sync_composer_controls_enabled()
        self._send_ready_reply()

    def _handle_button_clicked(self) -> None:
        if self._stops() and not self._voice_active:
            self.stop_requested.emit()
            return
        self._submit_draft(alternate=False)

    def _submit_draft(self, *, alternate: bool) -> None:
        if self._voice_active:
            self._voice_bar.primary_requested.emit()
            return
        if self._preparing_submission or self._awaiting_step_confirmation:
            return
        text = self._editor.toPlainText().strip()
        if self._attachment_bar.has_unready():
            return
        files = self._attachment_bar.ready_paths()
        if not text and not files:
            return
        signal = self.steering_submitted if self._steers(alternate=alternate) else self.message_submitted
        signal.emit(text, files, self.selected_fq_model_key())

    def _sync_composer_controls_enabled(self) -> None:
        can_edit = not self._preparing_submission and not self._awaiting_step_confirmation
        self._editor.setEnabled(can_edit)
        self._attach_button.setEnabled(can_edit)
        self._project_picker.setEnabled(can_edit)
        self._voice_button.setEnabled(can_edit and self._voice_enabled)
        send_enabled = can_edit and not self._attachment_bar.has_unready() and self._has_draft()
        stop_enabled = self._stops() and not self._awaiting_step_confirmation
        self._send_button.setEnabled(stop_enabled or send_enabled)
        # Writing or clearing the draft turns the one button between Stop and Send.
        self._sync_send_button_text()
        self._models.set_editable(can_edit)
        self._confirmation.continue_button.setEnabled(self._awaiting_step_confirmation)
        self._confirmation.stop_button.setEnabled(self._awaiting_step_confirmation)
