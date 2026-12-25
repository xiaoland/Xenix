from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QSignalBlocker, Signal
from PySide6.QtGui import QHideEvent, QShowEvent
from PySide6.QtWidgets import QLabel, QPlainTextEdit, QVBoxLayout, QWidget

from ...services.ai_providers import AIModelKind, AIProviderConfig, model_options
from ...services.ai_settings import VoiceSettings, transcription_settings
from ...services.transcription import TranscriptionSettings, VoiceVocabulary
from ..design import style_input, style_text
from ..picker import Picker
from ..semantic_identity import identify
from ..voice.microphones import Microphone, connected_microphones, watch_microphones
from ..voice.realtime import SpeechStream
from ..voice.transcribers import open_stream
from .model_selection import replace_model_options

# Other failures, such as a rejected key or no network, say nothing about the model.
_NOT_REALTIME = frozenset({"unavailable", "model_not_found", "InvalidParameter"})


class VoiceSettingsEditor(QWidget):
    """The microphone and word list, plus the recognition model when the user runs their own providers."""

    changed = Signal()

    def __init__(self, vocabulary_path: Path, microphone_path: Path, *, choose_model: bool) -> None:
        super().__init__()
        self._path = vocabulary_path
        self._choose_model = choose_model
        self._providers: list[AIProviderConfig] = []
        self._check: SpeechStream | None = None
        self._checked: TranscriptionSettings | None = None
        self._realtime = True
        self._saved = VoiceVocabulary.load(vocabulary_path)
        self._microphone_path = microphone_path
        self._saved_microphone = Microphone.load(microphone_path)
        self._default_microphone = Microphone()
        self._microphones: list[Microphone] | None = None
        self._microphone_label = QLabel()
        self.microphone_selector = identify(Picker(), "settings.voice.microphone")
        self._microphone_label.setBuddy(self.microphone_selector)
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
        layout.addWidget(self._microphone_label)
        layout.addWidget(self.microphone_selector)
        layout.addSpacing(12)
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
        self._show_microphones(self._saved_microphone)
        self.microphone_selector.currentIndexChanged.connect(self.changed)
        self._model_selector.activated.connect(self._check_model)
        self.retranslate_ui()

    @property
    def device_settings_changed(self) -> bool:
        """Whether anything kept on this computer, outside the AI settings, has unsaved edits."""
        return self.vocabulary_changed or self._selected_microphone() != self._saved_microphone

    def save_device_settings(self) -> None:
        self.save_vocabulary()
        selected = self._selected_microphone()
        if selected != self._saved_microphone:
            selected.save(self._microphone_path)
            self._saved_microphone = selected

    def showEvent(self, event: QShowEvent) -> None:
        # Loading the media backend is slow, so wait until the user opens this page.
        if self._microphones is None:
            watch_microphones(self, self._refresh_microphones)
        self._refresh_microphones()
        super().showEvent(event)
        self._check_model()

    def hideEvent(self, event: QHideEvent) -> None:
        self._stop_check()
        super().hideEvent(event)

    def _selected_model(self) -> TranscriptionSettings | None:
        return transcription_settings(self._providers, self.current_settings())

    def _check_model(self) -> None:
        """Open a session without sending audio. Published capabilities don't tell which realtime protocol a model speaks."""
        selected = self._selected_model()
        if not self._choose_model or not self.isVisible() or (selected is not None and selected == self._checked):
            return
        self._stop_check()
        self._checked = selected
        self._realtime = True
        self._show_model_hint()
        if selected is not None:
            self._check = open_stream(selected, str, self)
            self._check.opened.connect(self._stop_check)
            self._check.failed.connect(self._check_failed)

    def _stop_check(self) -> None:
        if self._check is None:
            return
        check, self._check = self._check, None
        if not check.ready:
            self._checked = None
        check.abort()

    def _check_failed(self, code: str) -> None:
        self._check = None
        if code in _NOT_REALTIME:
            self._realtime = False
            self._show_model_hint()
        else:
            self._checked = None

    def _show_model_hint(self) -> None:
        selected = self._selected_model()
        if selected is None:
            self._model_hint.setText(self.tr(
                "Add a speech recognition model such as qwen3-asr-flash-realtime to a provider on the AI page to use voice input."
            ))
        else:
            self._model_hint.setText(self.tr(
                "Voice input can't show words as you speak with {model}. "
                "Use a realtime model it supports, such as qwen3-asr-flash-realtime."
            ).format(model=selected.model))
        self._model_hint.setHidden(selected is not None and self._realtime)

    def _refresh_microphones(self) -> None:
        self._default_microphone, self._microphones = connected_microphones()
        self._show_microphones(self._selected_microphone())

    def _selected_microphone(self) -> Microphone:
        selected = self.microphone_selector.currentData()
        return selected if isinstance(selected, Microphone) else Microphone()

    def _show_microphones(self, selected: Microphone) -> None:
        """List what is connected, and keep an unplugged choice so it returns with the device."""
        blocker = QSignalBlocker(self.microphone_selector)
        self.microphone_selector.clear()
        default = self._default_microphone.name
        self.microphone_selector.addItem(
            self.tr("System default ({name})").format(name=default) if default else self.tr("System default"),
            Microphone(),
        )
        connected = self._microphones or []
        for microphone in connected:
            # A renamed device is still the same choice.
            same = microphone.id == selected.id
            self.microphone_selector.addItem(microphone.name, selected if same else microphone)
            if same:
                self.microphone_selector.setCurrentIndex(self.microphone_selector.count() - 1)
        if selected.id and all(microphone.id != selected.id for microphone in connected):
            self.microphone_selector.addItem(
                selected.name if self._microphones is None
                else self.tr("{name} (not connected)").format(name=selected.name),
                selected,
            )
            self.microphone_selector.setCurrentIndex(self.microphone_selector.count() - 1)
        blocker.unblock()

    def load_settings(self, settings: VoiceSettings) -> None:
        self._replace_choices(settings.fq_model_key)

    def current_settings(self) -> VoiceSettings:
        return VoiceSettings(fq_model_key=self._model_selector.currentData() or "")

    def set_providers(self, providers: list[AIProviderConfig]) -> None:
        selected = self.current_settings().fq_model_key
        self._providers = providers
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
        options = model_options(self._providers, AIModelKind.TRANSCRIPTION)
        replace_model_options(self._model_selector, options, selected, blank_label=self.tr("Automatic"))
        self._model_selector.setEnabled(bool(options))
        self._show_model_hint()

    def retranslate_ui(self) -> None:
        self._microphone_label.setText(self.tr("Microphone"))
        self._show_microphones(self._selected_microphone())
        self._model_label.setText(self.tr("Speech recognition model"))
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
