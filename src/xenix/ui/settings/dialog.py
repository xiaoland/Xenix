"""Settings dialog: tab composition and the cross-card save flow."""

from __future__ import annotations

from typing import TYPE_CHECKING

import logging
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QHideEvent, QShowEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ...build_info import WEBSITE_URL
from ...config import AppPaths
from ...edition import AUTOMATIC_TITLES_OFF_FILE
from ...exceptions import report_exception
from ...i18n import LANGUAGE_NAMES, TranslationManager
from ...services import answer_ui
from ...services.ai_providers import AIModelKind, AIProviderConfig, model_options
from ...services.ai_settings import AISettings, AISettingsChange, AISettingsService
from ...services.knowledge_indexes import KnowledgeIndexRequests
from ...services.ml.worker_settings import MLWorkerSettingsService
from ...services.paddle_ocr import PaddleOcrDeploymentPort
from ...services.transcription import VOCABULARY_FILE
from ..about_dialog import AboutDialog
from ..conversation.shortcuts import ConversationShortcuts, SHORTCUT_SETTINGS_FILE
from ..design import COLORS, apply_theme, style_button, style_tabs, style_text, new_combo, separator
from ..dialogs import show_message
from ..icons import icon
from ..semantic_identity import identify
from ._card import Card
from .contracts import SettingsTab
from .conversation import ConversationSettingsEditor
from .embedding import EmbeddingSettings
from .index_status import KnowledgeIndexStatus
from .ml_workers import MLWorkers
from .ocr import OcrSettings
from .provider import ProviderSettingsEditor
from .shortcuts import ShortcutSettingsEditor
from .voice import VoiceSettingsEditor
from ..voice.microphones import MICROPHONE_FILE

if TYPE_CHECKING:
    from ...consumer_study import ResponseStudy


@dataclass(frozen=True)
class SettingsEnvironment:
    paths: AppPaths
    log_path: Path
    db_path: Path
    translation_manager: TranslationManager


@dataclass(frozen=True, kw_only=True)
class SettingsCapabilities:
    managed_models: bool = False
    study: ResponseStudy | None = None
    ocr_deployment: PaddleOcrDeploymentPort | None = None
    knowledge_index: KnowledgeIndexRequests | None = None


_DEFAULT_CAPABILITIES = SettingsCapabilities()


class SettingsDialog(QDialog):
    agent_settings_saved = Signal()
    interactive_answers_changed = Signal()
    embedding_settings_saved = Signal()
    ml_worker_settings_saved = Signal()
    software_update_requested = Signal()

    def __init__(
        self,
        environment: SettingsEnvironment,
        ai_settings_service: AISettingsService,
        ml_worker_settings_service: MLWorkerSettingsService,
        capabilities: SettingsCapabilities = _DEFAULT_CAPABILITIES,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        apply_theme(self)
        self._environment = environment
        self._translation_manager = environment.translation_manager
        managed_models = capabilities.managed_models
        self._ai_settings_service = ai_settings_service
        self._managed_models = managed_models
        self._study = capabilities.study
        self._update_operation_active = False
        self._knowledge_index_service = capabilities.knowledge_index
        self._about_dialog: AboutDialog | None = None
        self._shutdown = False

        self._answer_preference = environment.paths.config / answer_ui.DISABLED_FILE
        self._interactive = QCheckBox()
        self._interactive.setChecked(not self._answer_preference.exists())
        identify(self._interactive, "settings.general.interactive-answers")
        self._interactive.clicked.connect(self._change_interactive_answers)
        self._answer_hint = QLabel()
        self._answer_hint.setWordWrap(True)
        style_text(self._answer_hint, "caption")
        self._titles_preference = environment.paths.config / AUTOMATIC_TITLES_OFF_FILE
        self._automatic_titles = QCheckBox()
        self._automatic_titles.setChecked(not self._titles_preference.exists())
        identify(self._automatic_titles, "settings.general.automatic-titles")
        self._automatic_titles.clicked.connect(self._change_automatic_titles)
        self._titles_hint = QLabel()
        self._titles_hint.setWordWrap(True)
        style_text(self._titles_hint, "caption")
        self._language_label = QLabel()
        self._language_selector = new_combo()
        self._about_button = QPushButton()
        self._save_button = QPushButton()
        style_button(self._about_button, "quiet")
        style_button(self._save_button, "primary")

        self._tabs = QTabWidget()
        style_tabs(self._tabs)
        self._shortcut_path = environment.paths.config / SHORTCUT_SETTINGS_FILE
        self._saved_shortcuts = ConversationShortcuts.load(self._shortcut_path)
        self._shortcut_settings = ShortcutSettingsEditor(self._saved_shortcuts)
        self._voice_settings = VoiceSettingsEditor(
            environment.paths.config / VOCABULARY_FILE, environment.paths.config / MICROPHONE_FILE,
            choose_model=not managed_models,
        )
        self._index_status = KnowledgeIndexStatus(capabilities.knowledge_index, managed_models=managed_models)
        self._feedback_timer = QTimer(self, singleShot=True, interval=1800)
        self._feedback_timer.timeout.connect(self._clear_feedback)

        if not managed_models:
            self._saved_settings = ai_settings_service.load()
            self._provider_editor = ProviderSettingsEditor(self._saved_settings.providers, parent=self)
            self._conversation_settings = ConversationSettingsEditor()
            self._embedding_settings = EmbeddingSettings()
            self._ocr_settings = OcrSettings(capabilities.ocr_deployment)
            self._ocr_card = Card(self._ocr_settings)
            if capabilities.ocr_deployment is None:
                self._ocr_card.hide()
            self._ml_workers = MLWorkers(ml_worker_settings_service)
            self._refresh_model_choices(self._saved_settings.providers)
            self._conversation_settings.load_settings(self._saved_settings.conversation)
            self._embedding_settings.load_settings(self._saved_settings.knowledge)
            self._voice_settings.load_settings(self._saved_settings.voice)

        self._tab_indexes: dict[SettingsTab, int] = {}
        self._assign_semantic_identities()

        self._build_ui()
        self._wire_events()
        self.retranslate_ui()
        self.resize(600 if managed_models else 760, 440 if managed_models else 716)

    def _assign_semantic_identities(self) -> None:
        identify(self._language_selector, "settings.general.language")
        identify(self._about_button, "settings.about.open")
        identify(self._save_button, "settings.save")

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 12, 20, 16)
        layout.setSpacing(12)
        layout.addWidget(self._tabs, 1)
        self._about_button.setIcon(icon("ph.info"))
        self._save_button.setMinimumWidth(82)
        self._feedback = QLabel()
        style_text(self._feedback, "caption")
        self._feedback.setWordWrap(True)
        self._feedback.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        general = QWidget()
        preferences = QVBoxLayout(general)
        preferences.setContentsMargins(0, 0, 0, 0)
        preferences.setSpacing(14)
        language = QHBoxLayout()
        self._language_label.setBuddy(self._language_selector)
        self._language_selector.setFixedWidth(self._shortcut_settings.CONTROL_WIDTH)
        language.addWidget(self._language_label)
        language.addStretch()
        language.addWidget(self._language_selector)
        preferences.addLayout(language)
        preferences.addWidget(self._interactive)
        preferences.addWidget(self._answer_hint)
        if self._managed_models:
            # The enterprise edition chooses a title model on the Conversation page instead.
            preferences.addWidget(self._automatic_titles)
            preferences.addWidget(self._titles_hint)
            self._enterprise = QLabel()
            self._enterprise.setOpenExternalLinks(True)
            self._enterprise.setWordWrap(True)
            style_text(self._enterprise, "caption")
            preferences.addWidget(self._enterprise)
            if self._study is not None:
                self._share = identify(QCheckBox(), "settings.general.share-responses")
                self._share.setChecked(self._study.choice)
                self._share.clicked.connect(self._change_sharing)
                self._share_hint = QLabel()
                self._share_hint.setWordWrap(True)
                self._share_hint.setOpenExternalLinks(True)
                style_text(self._share_hint, "caption")
                preferences.addWidget(self._share)
                preferences.addWidget(self._share_hint)
        preferences.addWidget(separator())
        preferences.addWidget(self._shortcut_settings)

        def add_tab(key: SettingsTab, glyph: str, *widgets: QWidget) -> None:
            # Only the page scrolls. Navigation and actions stay accessible.
            page = QScrollArea()
            page.setFrameShape(QFrame.Shape.NoFrame)
            page.setWidgetResizable(True)
            body = QWidget()
            apply_theme(body)
            content = QVBoxLayout(body)
            content.setContentsMargins(0, 12, 0, 0)
            content.setSpacing(12)
            for widget in widgets:
                content.addWidget(widget)
            content.addStretch()
            page.setWidget(body)
            self._tab_indexes[key] = self._tabs.addTab(page, icon(glyph), "")

        if not self._managed_models:
            add_tab(SettingsTab.AI, "ph.cpu", self._provider_editor)
            add_tab(SettingsTab.CONVERSATION, "ph.chats", Card(self._conversation_settings))
        add_tab(SettingsTab.SHORTCUTS, "ph.sliders-horizontal", Card(general))
        add_tab(SettingsTab.VOICE, "ph.microphone", Card(self._voice_settings))
        if self._managed_models:
            add_tab(SettingsTab.KNOWLEDGE_BASE, "ph.books", Card(self._index_status))
        else:
            add_tab(
                SettingsTab.KNOWLEDGE_BASE, "ph.books",
                Card(self._embedding_settings), self._ocr_card, Card(self._index_status),
            )
            add_tab(SettingsTab.ML_WORKERS, "ph.hard-drives", Card(self._ml_workers))

        actions_layout = QHBoxLayout()
        actions_layout.addWidget(self._about_button)
        actions_layout.addWidget(self._feedback, 1)
        actions_layout.addWidget(self._save_button)
        layout.addLayout(actions_layout)

    def _wire_events(self) -> None:
        self._tabs.currentChanged.connect(self._sync_knowledge_tab)
        self._about_button.clicked.connect(self._open_about_dialog)
        self._language_selector.currentIndexChanged.connect(self._on_language_changed)
        self._save_button.clicked.connect(self._save_agent_settings)
        self._tabs.currentChanged.connect(self._sync_footer)
        self._shortcut_settings.send_editor.keySequenceChanged.connect(self._sync_footer)
        self._shortcut_settings.alternate_editor.keySequenceChanged.connect(self._sync_footer)
        self._shortcut_settings.working_send.currentIndexChanged.connect(self._sync_footer)
        self._shortcut_settings.voice_editor.keySequenceChanged.connect(self._sync_footer)
        self._voice_settings.changed.connect(self._sync_footer)
        if not self._managed_models:
            self._provider_editor.providers_changed.connect(self._refresh_model_choices)
            self._ml_workers.worker_saved.connect(self.ml_worker_settings_saved.emit)

    def _clear_feedback(self) -> None:
        self._feedback_timer.stop()
        self._feedback.clear()

    def _sync_footer(self) -> None:
        self._clear_feedback()
        current = self._tabs.currentIndex()
        general = current == self._tab_indexes[SettingsTab.SHORTCUTS]
        try:
            shortcuts = self._shortcut_settings.current_settings()
        except ValueError:
            shortcuts = None
        self._shortcut_settings.defaults.setVisible(shortcuts != ConversationShortcuts())
        if self._managed_models:
            self._save_button.setVisible(general or current == self._tab_indexes[SettingsTab.VOICE])
            self._save_button.setEnabled(
                shortcuts is not None
                and (shortcuts != self._saved_shortcuts or self._voice_settings.device_settings_changed)
            )
        else:
            self._save_button.setVisible(current != self._tab_indexes[SettingsTab.ML_WORKERS])
            self._save_button.setEnabled(not general or shortcuts is not None)
        if general and shortcuts is None:
            self._feedback.setText(self.tr("Choose a different key for each shortcut."))
            self._feedback.setStyleSheet(f"color: {COLORS.error}")

    def _show_saved(self) -> None:
        self._sync_footer()
        self._feedback.setStyleSheet(f"color: {COLORS.success}")
        self._feedback.setText(self.tr("Saved"))
        self._feedback_timer.start()

    def retranslate_ui(self) -> None:
        self.setWindowTitle(self.tr("Settings"))
        self._language_label.setText(self.tr("Interface language"))
        self._interactive.setText(self.tr("Enable interactive answers"))
        self._automatic_titles.setText(self.tr("Name new conversations automatically"))
        self._titles_hint.setText(self.tr(
            "Xenix AI gives each new conversation a short name. Turn off to name it after your first message."
        ))
        if self._managed_models:
            site = WEBSITE_URL.rstrip("/")
            enterprise = self.tr("Enterprise edition")
            self._enterprise.setText(self.tr("Use your own model provider and keys with the {link}.").format(
                link=f'<a style="color:{COLORS.link}" href="{site}/enterprise/">{enterprise}</a>'
            ))
            if self._study is not None:
                privacy = self.tr("Privacy notice")
                self._share.setText(self.tr("Share questions, answers and interactions"))
                self._share_hint.setText(self.tr(
                    "New exchanges on this device can be reviewed by people to improve replies. Stored for 30 days. Turning this off does not affect analysis."
                ) + f' <a style="color:{COLORS.link}" href="{site}/legal/privacy/">{privacy}</a>')
        self._answer_hint.setText(self.tr(
            "Run AI-generated controls locally to compare options and try different values. "
            "Figures may be inaccurate. Turn off to show text only."
        ))
        self._tabs.setTabText(self._tab_indexes[SettingsTab.SHORTCUTS], self.tr("General"))
        self._tabs.setTabText(self._tab_indexes[SettingsTab.VOICE], self.tr("Voice"))
        self._tabs.setTabText(self._tab_indexes[SettingsTab.KNOWLEDGE_BASE], self.tr("Knowledge Base"))
        self._shortcut_settings.retranslate_ui()
        self._voice_settings.retranslate_ui()
        self._index_status.retranslate_ui()
        if not self._managed_models:
            self._tabs.setTabText(self._tab_indexes[SettingsTab.AI], self.tr("AI"))
            self._tabs.setTabText(self._tab_indexes[SettingsTab.CONVERSATION], self.tr("Conversation"))
            self._tabs.setTabText(self._tab_indexes[SettingsTab.ML_WORKERS], self.tr("ML Workers"))
            self._provider_editor.retranslate_ui()
            self._conversation_settings.retranslate_ui()
            self._embedding_settings.retranslate_ui()
            self._ocr_settings.retranslate_ui()
            self._ml_workers.retranslate_ui()
        self._about_button.setText(self.tr("About"))
        self._save_button.setText(self.tr("Save"))
        self._reload_language_options()
        self._sync_footer()

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)

    def show_tab(self, tab: SettingsTab) -> None:
        index = self._tab_indexes.get(SettingsTab(tab), self._tab_indexes[SettingsTab.SHORTCUTS])
        if not self._tabs.isTabVisible(index):
            index = self._tab_indexes[SettingsTab.SHORTCUTS]
        self._tabs.setCurrentIndex(index)

    def showEvent(self, event: QShowEvent) -> None:
        if self._shutdown:
            super().showEvent(event)
            self.hide()
            return
        self._voice_settings.reload_vocabulary()
        self._sync_footer()
        self._sync_knowledge_tab()
        super().showEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        self._clear_feedback()
        self._deactivate()
        super().hideEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._deactivate()
        super().closeEvent(event)

    def _deactivate(self) -> None:
        if not self._managed_models:
            self._ocr_settings.deactivate()
        self._index_status.deactivate()

    def _sync_knowledge_tab(self) -> None:
        if self.isVisible() and self._tabs.currentIndex() == self._tab_indexes[SettingsTab.KNOWLEDGE_BASE]:
            if not self._managed_models:
                self._ocr_settings.activate()
            self._index_status.activate()
        else:
            self._deactivate()

    def shutdown(self) -> None:
        """Quiesce UI-owned OCR tasks before their application services close."""
        if self._shutdown:
            return
        self._shutdown = True
        self._clear_feedback()
        self._deactivate()
        if not self._managed_models:
            self._ocr_settings.shutdown()
        self._index_status.shutdown()

    def _reload_language_options(self) -> None:
        current_locale = self._translation_manager.current_locale()
        self._language_selector.blockSignals(True)
        self._language_selector.clear()
        for locale_code in self._translation_manager.supported_locales():
            self._language_selector.addItem(LANGUAGE_NAMES[locale_code], locale_code)
        index = self._language_selector.findData(current_locale)
        if index >= 0:
            self._language_selector.setCurrentIndex(index)
        self._language_selector.blockSignals(False)

    def _change_sharing(self, checked: bool) -> None:
        if self._study is None:
            return
        try:
            self._study.select(checked)
        except OSError as exc:
            show_message("error", self, self.tr("Could not save sharing preference on this device"), str(exc))

    def _change_automatic_titles(self, checked: bool) -> None:
        try:
            if checked:
                self._titles_preference.unlink(missing_ok=True)
            else:
                self._titles_preference.parent.mkdir(parents=True, exist_ok=True)
                self._titles_preference.touch()
        except OSError as exc:
            self._automatic_titles.setChecked(not checked)
            show_message("error", self, self.tr("Unable to save the conversation naming preference"), str(exc))

    def _change_interactive_answers(self, checked: bool) -> None:
        try:
            if checked:
                self._answer_preference.unlink(missing_ok=True)
            else:
                self._answer_preference.parent.mkdir(parents=True, exist_ok=True)
                self._answer_preference.touch()
        except OSError as exc:
            self._interactive.setChecked(not checked)
            show_message("error", self, self.tr("Unable to save the interactive answer preference"), str(exc))
            return
        self.interactive_answers_changed.emit()

    def _on_language_changed(self, _index: int) -> None:
        locale_code = self._language_selector.currentData()
        if locale_code is None:
            return
        try:
            self._translation_manager.set_locale(str(locale_code))
            self.retranslate_ui()
            if self._about_dialog is not None:
                self._about_dialog.retranslate_ui()
        except Exception as exc:
            logging.getLogger(__name__).exception("UI operation failed: %s", exc)
            self._reload_language_options()
            show_message(
                "error",
                self,
                self.tr("Language Switch Failed"),
                self.tr("Unable to switch the application language.\n\n{details}").format(details=str(exc)),
            )

    def open_about(self) -> None:
        """Open About on its own, as the macOS application menu does."""
        self._open_about_dialog()

    def _open_about_dialog(self) -> None:
        if self._about_dialog is None:
            self._about_dialog = AboutDialog(
                paths=self._environment.paths,
                log_path=self._environment.log_path,
                db_path=self._environment.db_path,
                parent=self,
            )
            self._about_dialog.software_update_requested.connect(
                self.software_update_requested.emit
            )
            self._about_dialog.set_update_operation_active(
                self._update_operation_active
            )
        self._about_dialog.show()
        self._about_dialog.raise_()
        self._about_dialog.activateWindow()

    def set_update_operation_active(self, active: bool) -> None:
        self._update_operation_active = active
        if self._about_dialog is not None:
            self._about_dialog.set_update_operation_active(active)

    def _refresh_model_choices(self, providers: list[AIProviderConfig]) -> None:
        self._conversation_settings.set_model_options(model_options(providers, AIModelKind.CHAT))
        self._embedding_settings.set_model_options(model_options(providers, AIModelKind.EMBEDDING))
        self._voice_settings.set_providers(providers)

    def _save_agent_settings(self) -> None:
        self._clear_feedback()
        try:
            shortcuts = self._shortcut_settings.current_settings()
        except ValueError:
            self.show_tab(SettingsTab.SHORTCUTS)
            self._sync_footer()
            self._shortcut_settings.alternate_editor.setFocus()
            return
        if self._managed_models:
            self._save_managed_settings(shortcuts)
            return
        settings = self._edited_settings()
        if settings is None:
            return
        try:
            change = self._ai_settings_service.plan_change(
                self._saved_settings, settings, indexes=self._knowledge_index_service,
            )
        except Exception as exc:
            report_exception(exc)
            return
        rebuild_choice = "none"
        if change.enqueue_vector_rebuild is not None:
            rebuild_choice = self._confirm_embedding_compatibility_change()
            if rebuild_choice == "cancel":
                return
        try:
            self._ai_settings_service.save(settings)
            if shortcuts != self._saved_shortcuts:
                shortcuts.save(self._shortcut_path)
            self._voice_settings.save_device_settings()
        except Exception as exc:
            logging.getLogger(__name__).exception("UI operation failed: %s", exc)
            show_message("warning", self, self.tr("Settings"), str(exc))
            return
        self._apply_saved_settings(settings, shortcuts, change, rebuild=rebuild_choice == "rebuild")

    def _edited_settings(self) -> AISettings | None:
        knowledge = self._embedding_settings.current_settings()
        if knowledge.enabled and not knowledge.fq_model_key:
            show_message(
                "warning",
                self, self.tr("Settings"), self.tr("Select an embedding model to enable text vectors."),
            )
            return None
        try:
            return AISettings(
                providers=self._provider_editor.current_providers(),
                conversation=self._conversation_settings.current_settings(),
                knowledge=knowledge,
                voice=self._voice_settings.current_settings(),
            )
        except Exception as exc:
            logging.getLogger(__name__).exception("UI operation failed: %s", exc)
            show_message("warning", self, self.tr("Settings"), str(exc))
            return None

    def _apply_saved_settings(
        self, settings: AISettings, shortcuts: ConversationShortcuts, change: AISettingsChange, *, rebuild: bool,
    ) -> None:
        """Notify consumers and optionally enqueue a rebuild only after both writes succeed."""
        refresh_conversation = shortcuts != self._saved_shortcuts or change.conversation_choices_changed
        self._saved_settings = settings
        self._saved_shortcuts = shortcuts
        if refresh_conversation:
            self.agent_settings_saved.emit()
        if change.embedding_changed:
            self.embedding_settings_saved.emit()
        if rebuild and change.enqueue_vector_rebuild is not None:
            try:
                change.enqueue_vector_rebuild()
            except Exception as exc:
                report_exception(exc)
        if change.vector_profile_changed:
            self._index_status.refresh()
        self._show_saved()

    def _save_managed_settings(self, shortcuts: ConversationShortcuts) -> None:
        if shortcuts == self._saved_shortcuts and not self._voice_settings.device_settings_changed:
            return
        try:
            shortcuts.save(self._shortcut_path)
            self._voice_settings.save_device_settings()
        except OSError as exc:
            show_message("warning", self, self.tr("Settings"), str(exc))
            return
        self._saved_shortcuts = shortcuts
        self.agent_settings_saved.emit()
        self._show_saved()

    def _confirm_embedding_compatibility_change(self) -> str:
        message = QMessageBox(self)
        message.setIcon(QMessageBox.Icon.Warning)
        message.setWindowTitle(self.tr("Rebuild text vectors?"))
        message.setText(
            self.tr(
                "Semantic search needs text vectors compatible with these settings. "
                "Rebuild the vectors for the current Knowledge content now?"
            )
        )
        rebuild = message.addButton(
            self.tr("Save and rebuild now"),
            QMessageBox.ButtonRole.AcceptRole,
        )
        save_only = message.addButton(
            self.tr("Save; rebuild later"),
            QMessageBox.ButtonRole.ActionRole,
        )
        cancel = message.addButton(QMessageBox.StandardButton.Cancel)
        message.setDefaultButton(rebuild)
        message.exec()
        selected = message.clickedButton()
        if selected is rebuild:
            return "rebuild"
        if selected is save_only:
            return "later"
        if selected is cancel:
            return "cancel"
        return "cancel"
