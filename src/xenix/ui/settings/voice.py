from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, Signal
from PySide6.QtWidgets import QLabel, QPlainTextEdit, QVBoxLayout, QWidget

from ...services.ai_providers import AIModelOption
from ...services.ai_settings import VoiceSettings
from ...services.transcription import VoiceVocabulary
from ..design import style_input, style_text
from ..picker import Picker
from ..semantic_identity import identify
from .model_selection import replace_model_options


class VoiceSettingsEditor(QWidget):
    """The word list, plus the recognition model when the user runs their own providers."""

    changed = Signal()

    def __init__(self, vocabulary_path: Path, *, choose_model: bool) -> None:
        super().__init__()
        self._path = vocabulary_path
        self._options: list[AIModelOption] = []
        self._saved = VoiceVocabulary.load(vocabulary_path)
        self._model_label = QLabel()
        self._model_selector = identify(Picker(), "settings.voice.model")
        self._model_label.setBuddy(self._model_selector)
        self._model_hint = QLabel()
        self._title = QLabel()
        self._hint = QLabel()
        self.terms_editor = identify(QPlainTextEdit(), "settings.voice.vocabulary")
        self.terms_editor.setMinimumHeight(180)
        self.terms_editor.setTabChangesFocus(True)
        style_input(self.terms_editor)
        style_text(self._title, "heading")
        for hint in (self._model_hint, self._hint):
            hint.setWordWrap(True)
            style_text(hint, "caption")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        if choose_model:
            layout.addWidget(self._model_label)
            layout.addWidget(self._model_selector)
            layout.addWidget(self._model_hint)
            layout.addSpacing(12)
        layout.addWidget(self._title)
        layout.addWidget(self._hint)
        layout.addWidget(self.terms_editor)
        self.terms_editor.setPlainText("\n".join(self._saved.terms))
        self.terms_editor.textChanged.connect(self.changed)
        self.retranslate_ui()

    def load_settings(self, settings: VoiceSettings) -> None:
        self._replace_choices(settings.fq_model_key)

    def current_settings(self) -> VoiceSettings:
        return VoiceSettings(fq_model_key=self._model_selector.currentData() or "")

    def set_model_options(self, options: list[AIModelOption]) -> None:
        selected = self.current_settings().fq_model_key
        self._options = options
        self._replace_choices(selected)

    @property
    def vocabulary_changed(self) -> bool:
        return VoiceVocabulary.from_text(self.terms_editor.toPlainText()) != self._saved

    def reload_vocabulary(self) -> None:
        """Show words added from the composer, unless the user is in the middle of editing the list."""
        if not self.vocabulary_changed:
            self._show(VoiceVocabulary.load(self._path))

    def save_vocabulary(self) -> None:
        if not self.vocabulary_changed:
            return
        # Words added from the composer since this list was loaded are not in the editor. Keep them.
        added = [term for term in VoiceVocabulary.load(self._path).terms if term not in self._saved.terms]
        edited = VoiceVocabulary.from_text(self.terms_editor.toPlainText())
        vocabulary = VoiceVocabulary(terms=[*added, *edited.terms])
        vocabulary.save(self._path)
        self._show(vocabulary)

    def _show(self, vocabulary: VoiceVocabulary) -> None:
        self._saved = vocabulary
        text = "\n".join(vocabulary.terms)
        if text != self.terms_editor.toPlainText():
            self.terms_editor.setPlainText(text)

    def _replace_choices(self, selected: str) -> None:
        replace_model_options(self._model_selector, self._options, selected, blank_label=self.tr("Automatic"))
        self._model_selector.setEnabled(bool(self._options))
        self._model_hint.setHidden(bool(self._options))

    def retranslate_ui(self) -> None:
        self._model_label.setText(self.tr("Speech recognition model"))
        self._model_hint.setText(self.tr(
            "Add a speech recognition model such as qwen3-asr-flash to a provider on the AI page to use voice input."
        ))
        self._title.setText(self.tr("Voice dictionary"))
        self._hint.setText(self.tr(
            "Add names, abbreviations, and terms exactly as you want them written, one per line. "
            "Your words, along with file, project, and column names from the conversation, "
            "are sent with each recording to improve recognition."
        ))
        self.terms_editor.setAccessibleName(self.tr("Voice dictionary"))
        self._replace_choices(self.current_settings().fq_model_key)

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)
