"""Settings dialog: tab composition and the cross-card save flow."""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QEvent, Signal
from PySide6.QtWidgets import (
    QComboBox,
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

from ...config import AppPaths
from ...exceptions import report_exception
from ...i18n import TranslationManager
from ...services.ai_providers import AIModelKind, AIProviderConfig, model_options
from ...services.ai_settings import AISettings, AISettingsService
from ...services.embedding_service import (
    EmbeddingProfile,
    EmbeddingSettings as ResolvedEmbeddingSettings,
    embedding_profile_from_settings,
)
from ...services.knowledge_index_service import (
    KnowledgeIndexKind,
    KnowledgeIndexService,
)
from ...services.ml.worker_settings import MLWorkerSettingsService
from ...services.paddle_ocr import PaddleOcrDeploymentService
from ...services.update_service import UpdateService
from ..about_dialog import AboutDialog
from ..conversation.shortcuts import ConversationShortcuts, SHORTCUT_SETTINGS_FILE
from ..design import apply_theme, style_button, style_combo, style_scrollbar, style_tabs
from ..dialogs import show_message, style_message_box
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


def _active_embedding_profile(settings: ResolvedEmbeddingSettings) -> EmbeddingProfile | None:
    return embedding_profile_from_settings(settings) if settings.enabled else None


class SettingsDialog(QDialog):
    agent_settings_saved = Signal()
    embedding_settings_saved = Signal()
    ml_worker_settings_saved = Signal()
    software_update_requested = Signal()

    def __init__(
        self,
        paths: AppPaths,
        log_path: Path,
        db_path: Path,
        translation_manager: TranslationManager,
        ai_settings_service: AISettingsService,
        ml_worker_settings_service: MLWorkerSettingsService,
        update_service: UpdateService | None = None,
        paddle_ocr_deployment: PaddleOcrDeploymentService | None = None,
        knowledge_index_service: KnowledgeIndexService | None = None,
        parent: QWidget | None = None,
        *,
        managed_models: bool = False,
    ) -> None:
        super().__init__(parent)
        apply_theme(self)
        self._paths = paths
        self._log_path = log_path
        self._db_path = db_path
        self._translation_manager = translation_manager
        self._ai_settings_service = ai_settings_service
        self._managed_models = managed_models
        saved_settings = ai_settings_service.load()
        self._saved_settings = saved_settings
        self._software_updates_available = update_service is not None
        self._update_operation_active = False
        self._knowledge_index_service = knowledge_index_service
        self._about_dialog: AboutDialog | None = None
        self._shutdown = False

        self._language_label = QLabel()
        self._language_selector = QComboBox()
        self._about_button = QPushButton()
        self._save_button = QPushButton()
        style_combo(self._language_selector)
        style_button(self._about_button, "quiet")
        style_button(self._save_button, "primary")

        self._tabs = QTabWidget()
        style_tabs(self._tabs)
        self._provider_editor = ProviderSettingsEditor(saved_settings.providers, parent=self)

        self._conversation_card = Card()
        self._conversation_settings = ConversationSettingsEditor()
        self._conversation_card.set_content(self._conversation_settings)
        self._shortcut_path = paths.config / SHORTCUT_SETTINGS_FILE
        self._saved_shortcuts = ConversationShortcuts.load(self._shortcut_path)
        self._shortcut_settings = ShortcutSettingsEditor(self._saved_shortcuts)
        self._shortcut_card = Card()
        self._shortcut_card.set_content(self._shortcut_settings)

        self._embedding_card = Card()
        self._embedding_settings = EmbeddingSettings()
        self._embedding_card.set_content(self._embedding_settings)

        self._ocr_card = Card()
        self._ocr_settings = OcrSettings(paddle_ocr_deployment)
        self._ocr_card.set_content(self._ocr_settings)

        self._index_card = Card()
        self._index_status = KnowledgeIndexStatus(knowledge_index_service)
        self._index_card.set_content(self._index_status)

        self._ml_workers_card = Card()
        self._ml_workers = MLWorkers(ml_worker_settings_service)
        self._ml_workers_card.set_content(self._ml_workers)

        self._tab_indexes: dict[SettingsTab, int] = {}
        self._assign_semantic_identities()

        self._build_ui()
        self._wire_events()
        self._refresh_model_choices(saved_settings.providers)
        self._conversation_settings.load_settings(saved_settings.conversation)
        self._embedding_settings.load_settings(saved_settings.knowledge)
        self.retranslate_ui()
        self.resize(760, 760)

    def _assign_semantic_identities(self) -> None:
        identify(self._language_selector, "settings.general.language")
        identify(self._about_button, "settings.about.open")
        identify(self._save_button, "settings.save")

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(16)

        header_layout = QHBoxLayout()
        header_layout.setSpacing(8)
        header_layout.addWidget(self._language_label)
        header_layout.addWidget(self._language_selector)
        header_layout.addStretch(1)
        layout.addLayout(header_layout)

        scroll = QScrollArea()
        style_scrollbar(scroll.verticalScrollBar(), transient=True)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll_content = QWidget()
        scroll_layout = QVBoxLayout(scroll_content)
        scroll_layout.setContentsMargins(0, 0, 0, 0)
        scroll_layout.setSpacing(16)
        scroll.setWidget(scroll_content)

        ai_tab = QWidget()
        ai_layout = QVBoxLayout(ai_tab)
        ai_layout.setContentsMargins(12, 12, 12, 12)
        ai_layout.setSpacing(16)
        ai_layout.addWidget(self._provider_editor)
        ai_layout.addStretch(1)

        conversation_tab = QWidget()
        conversation_layout = QVBoxLayout(conversation_tab)
        conversation_layout.setContentsMargins(12, 12, 12, 12)
        conversation_layout.addWidget(self._conversation_card)
        conversation_layout.addStretch(1)

        shortcuts_tab = QWidget()
        shortcuts_layout = QVBoxLayout(shortcuts_tab)
        shortcuts_layout.setContentsMargins(12, 12, 12, 12)
        shortcuts_layout.addWidget(self._shortcut_card)
        shortcuts_layout.addStretch(1)

        knowledge_tab = QWidget()
        knowledge_layout = QVBoxLayout(knowledge_tab)
        knowledge_layout.setContentsMargins(12, 12, 12, 12)
        knowledge_layout.setSpacing(16)
        knowledge_layout.addWidget(self._embedding_card)
        knowledge_layout.addWidget(self._ocr_card)
        knowledge_layout.addWidget(self._index_card)
        knowledge_layout.addStretch(1)

        ml_workers_tab = QWidget()
        ml_workers_layout = QVBoxLayout(ml_workers_tab)
        ml_workers_layout.setContentsMargins(12, 12, 12, 12)
        ml_workers_layout.setSpacing(16)
        ml_workers_layout.addWidget(self._ml_workers_card)
        ml_workers_layout.addStretch(1)

        self._tab_indexes = {
            SettingsTab.AI: self._tabs.addTab(ai_tab, ""),
            SettingsTab.CONVERSATION: self._tabs.addTab(conversation_tab, ""),
            SettingsTab.SHORTCUTS: self._tabs.addTab(shortcuts_tab, ""),
            SettingsTab.KNOWLEDGE_BASE: self._tabs.addTab(knowledge_tab, ""),
            SettingsTab.ML_WORKERS: self._tabs.addTab(ml_workers_tab, ""),
        }
        if self._managed_models:
            self._tabs.setTabVisible(self._tab_indexes[SettingsTab.AI], False)
            self._tabs.setTabVisible(self._tab_indexes[SettingsTab.CONVERSATION], False)
            self._embedding_card.hide()
        scroll_layout.addWidget(self._tabs)
        scroll_layout.addStretch(1)
        layout.addWidget(scroll, 1)

        actions_layout = QHBoxLayout()
        actions_layout.addWidget(self._about_button)
        actions_layout.addStretch(1)
        actions_layout.addWidget(self._save_button)
        layout.addLayout(actions_layout)

    def _wire_events(self) -> None:
        self._tabs.currentChanged.connect(self._sync_knowledge_tab)
        self._about_button.clicked.connect(self._open_about_dialog)
        self._language_selector.currentIndexChanged.connect(self._on_language_changed)
        self._save_button.clicked.connect(self._save_agent_settings)
        self._tabs.currentChanged.connect(self._sync_footer)
        self._provider_editor.providers_changed.connect(self._refresh_model_choices)
        self._ml_workers.worker_saved.connect(self.ml_worker_settings_saved.emit)
        self._sync_footer()

    def _sync_footer(self) -> None:
        self._save_button.setVisible(self._tabs.currentIndex() != self._tab_indexes[SettingsTab.ML_WORKERS])

    def retranslate_ui(self) -> None:
        self.setWindowTitle(self.tr("Settings"))
        self._language_label.setText(self.tr("Language"))
        self._tabs.setTabText(self._tab_indexes[SettingsTab.AI], self.tr("AI"))
        self._tabs.setTabText(self._tab_indexes[SettingsTab.CONVERSATION], self.tr("Conversation"))
        self._tabs.setTabText(self._tab_indexes[SettingsTab.SHORTCUTS], self.tr("Keyboard Shortcuts"))
        self._tabs.setTabText(
            self._tab_indexes[SettingsTab.KNOWLEDGE_BASE],
            self.tr("Knowledge Base"),
        )
        self._tabs.setTabText(
            self._tab_indexes[SettingsTab.ML_WORKERS],
            self.tr("ML Workers"),
        )
        self._provider_editor.retranslate_ui()
        self._conversation_settings.retranslate_ui()
        self._shortcut_settings.retranslate_ui()
        self._embedding_settings.retranslate_ui()
        self._ocr_settings.retranslate_ui()
        self._index_status.retranslate_ui()
        self._ml_workers.retranslate_ui()
        self._about_button.setText(self.tr("About"))
        self._save_button.setText(self.tr("Save"))
        self._reload_language_options()

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)

    def show_tab(self, tab: SettingsTab) -> None:
        index = self._tab_indexes[SettingsTab(tab)]
        if not self._tabs.isTabVisible(index):
            index = self._tab_indexes[SettingsTab.SHORTCUTS]
        self._tabs.setCurrentIndex(index)

    def showEvent(self, event) -> None:
        if self._shutdown:
            super().showEvent(event)
            self.hide()
            return
        self._sync_knowledge_tab()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._deactivate()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        self._deactivate()
        super().closeEvent(event)

    def _deactivate(self) -> None:
        self._ocr_settings.deactivate()
        self._index_status.deactivate()

    def _sync_knowledge_tab(self) -> None:
        if self.isVisible() and self._tabs.currentIndex() == self._tab_indexes[SettingsTab.KNOWLEDGE_BASE]:
            self._ocr_settings.activate()
            self._index_status.activate()
        else:
            self._deactivate()

    def shutdown(self) -> None:
        """Quiesce UI-owned OCR tasks before their application services close."""
        if self._shutdown:
            return
        self._shutdown = True
        self._deactivate()
        self._ocr_settings.shutdown()
        self._index_status.shutdown()

    def _reload_language_options(self) -> None:
        current_locale = self._translation_manager.current_locale()
        labels = {
            "en_US": self.tr("English"),
            "zh_CN": self.tr("Simplified Chinese"),
        }
        self._language_selector.blockSignals(True)
        self._language_selector.clear()
        for locale_code in self._translation_manager.supported_locales():
            self._language_selector.addItem(labels[locale_code], locale_code)
        index = self._language_selector.findData(current_locale)
        if index >= 0:
            self._language_selector.setCurrentIndex(index)
        self._language_selector.blockSignals(False)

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

    def _open_about_dialog(self) -> None:
        if self._about_dialog is None:
            self._about_dialog = AboutDialog(
                paths=self._paths,
                log_path=self._log_path,
                db_path=self._db_path,
                software_updates_available=self._software_updates_available,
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

    def _save_agent_settings(self) -> None:
        try:
            shortcuts = self._shortcut_settings.current_settings()
        except ValueError:
            self.show_tab(SettingsTab.SHORTCUTS)
            show_message("warning", self, self.tr("Settings"), self.tr("Choose two distinct keyboard shortcuts."))
            return
        knowledge = self._embedding_settings.current_settings()
        if knowledge.enabled and not knowledge.fq_model_key:
            show_message(
                "warning",
                self, self.tr("Settings"), self.tr("Select an embedding model to enable text vectors."),
            )
            return
        rebuild_choice = "none"
        try:
            settings = AISettings(
                providers=self._provider_editor.current_providers(),
                conversation=self._conversation_settings.current_settings(),
                knowledge=knowledge,
            )
            embedding_settings = settings.embedding_settings()
        except Exception as exc:
            logging.getLogger(__name__).exception("UI operation failed: %s", exc)
            show_message("warning", self, self.tr("Settings"), str(exc))
            return
        previous = self._saved_settings
        previous_embedding = previous.embedding_settings()
        profile = _active_embedding_profile(embedding_settings)
        profile_changed = profile != _active_embedding_profile(previous_embedding)
        try:
            confirmation_required = (
                profile_changed
                and profile is not None
                and self._knowledge_index_service is not None
                and self._knowledge_index_service.needs_vector_rebuild(profile)
            )
        except Exception as exc:
            report_exception(exc)
            return
        if confirmation_required:
            rebuild_choice = self._confirm_embedding_compatibility_change()
            if rebuild_choice == "cancel":
                return
        try:
            self._ai_settings_service.save(settings)
            if shortcuts != self._saved_shortcuts:
                shortcuts.save(self._shortcut_path)
        except Exception as exc:
            logging.getLogger(__name__).exception("UI operation failed: %s", exc)
            show_message("warning", self, self.tr("Settings"), str(exc))
            return
        refresh_conversation = (
            shortcuts != self._saved_shortcuts
            or settings.conversation != previous.conversation
            or model_options(settings.providers, AIModelKind.CHAT)
            != model_options(previous.providers, AIModelKind.CHAT)
        )
        self._saved_settings = settings
        self._saved_shortcuts = shortcuts
        if refresh_conversation:
            self.agent_settings_saved.emit()
        if embedding_settings != previous_embedding:
            self.embedding_settings_saved.emit()
        if rebuild_choice == "rebuild" and self._knowledge_index_service is not None:
            try:
                self._knowledge_index_service.enqueue_rebuild(
                    (KnowledgeIndexKind.TEXT_VECTOR,),
                    trigger="settings_change",
                )
            except Exception as exc:
                report_exception(exc)
        if profile_changed:
            self._index_status.refresh()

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
        style_message_box(message)
        message.exec()
        selected = message.clickedButton()
        if selected is rebuild:
            return "rebuild"
        if selected is save_only:
            return "later"
        if selected is cancel:
            return "cancel"
        return "cancel"
