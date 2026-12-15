"""Settings dialog: tab composition and the cross-card save flow."""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QHideEvent, QShowEvent
from PySide6.QtWidgets import (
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
from ...i18n import LANGUAGE_NAMES, TranslationManager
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
from ..design import COLORS, apply_theme, style_button, style_scrollbar, style_tabs, style_text
from ..dialogs import show_message, style_message_box
from ..icons import icon
from ..picker import Picker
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
        self._software_updates_available = update_service is not None
        self._update_operation_active = False
        self._knowledge_index_service = knowledge_index_service
        self._about_dialog: AboutDialog | None = None
        self._shutdown = False

        self._language_label = QLabel()
        self._language_selector = Picker()
        self._about_button = QPushButton()
        self._save_button = QPushButton()
        style_button(self._about_button, "quiet")
        style_button(self._save_button, "primary")

        self._tabs = QTabWidget()
        style_tabs(self._tabs)
        self._shortcut_path = paths.config / SHORTCUT_SETTINGS_FILE
        self._saved_shortcuts = ConversationShortcuts.load(self._shortcut_path)
        self._shortcut_settings = ShortcutSettingsEditor(self._saved_shortcuts)
        self._index_status = KnowledgeIndexStatus(knowledge_index_service, managed_models=managed_models)
        self._feedback_timer = QTimer(self, singleShot=True, interval=1800)
        self._feedback_timer.timeout.connect(self._clear_feedback)

        if not managed_models:
            self._saved_settings = ai_settings_service.load()
            self._provider_editor = ProviderSettingsEditor(self._saved_settings.providers, parent=self)
            self._conversation_settings = ConversationSettingsEditor()
            self._embedding_settings = EmbeddingSettings()
            self._ocr_settings = OcrSettings(paddle_ocr_deployment)
            self._ml_workers = MLWorkers(ml_worker_settings_service)
            self._refresh_model_choices(self._saved_settings.providers)
            self._conversation_settings.load_settings(self._saved_settings.conversation)
            self._embedding_settings.load_settings(self._saved_settings.knowledge)

        self._tab_indexes: dict[SettingsTab, int] = {}
        self._assign_semantic_identities()

        self._build_ui()
        self._wire_events()
        self.retranslate_ui()
        self.resize(534 if managed_models else 760, 364 if managed_models else 716)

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
        divider = QFrame()
        divider.setFixedHeight(1)
        divider.setStyleSheet(f"background: {COLORS.line}")
        preferences.addWidget(divider)
        preferences.addWidget(self._shortcut_settings)

        def add_tab(key: SettingsTab, glyph: str, *widgets: QWidget) -> None:
            # Only the page scrolls. Navigation and actions stay accessible.
            page = QScrollArea()
            style_scrollbar(page.verticalScrollBar(), transient=True)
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
        if self._managed_models:
            add_tab(SettingsTab.KNOWLEDGE_BASE, "ph.books", Card(self._index_status))
        else:
            add_tab(
                SettingsTab.KNOWLEDGE_BASE, "ph.books",
                Card(self._embedding_settings), Card(self._ocr_settings), Card(self._index_status),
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
        self._shortcut_settings.steer_editor.keySequenceChanged.connect(self._sync_footer)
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
            self._save_button.setVisible(general)
            self._save_button.setEnabled(shortcuts is not None and shortcuts != self._saved_shortcuts)
        else:
            self._save_button.setVisible(current != self._tab_indexes[SettingsTab.ML_WORKERS])
            self._save_button.setEnabled(not general or shortcuts is not None)
        if general and shortcuts is None:
            self._feedback.setText(self.tr("Choose two distinct keyboard shortcuts."))
            self._feedback.setStyleSheet(f"color: {COLORS.error}")

    def _show_saved(self) -> None:
        self._sync_footer()
        self._feedback.setStyleSheet(f"color: {COLORS.success}")
        self._feedback.setText(self.tr("Saved"))
        self._feedback_timer.start()

    def retranslate_ui(self) -> None:
        self.setWindowTitle(self.tr("Settings"))
        self._language_label.setText(self.tr("Interface language"))
        self._tabs.setTabText(self._tab_indexes[SettingsTab.SHORTCUTS], self.tr("General"))
        self._tabs.setTabText(self._tab_indexes[SettingsTab.KNOWLEDGE_BASE], self.tr("Knowledge Base"))
        self._shortcut_settings.retranslate_ui()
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
        self._clear_feedback()
        try:
            shortcuts = self._shortcut_settings.current_settings()
        except ValueError:
            self.show_tab(SettingsTab.SHORTCUTS)
            self._sync_footer()
            self._shortcut_settings.steer_editor.setFocus()
            return
        if self._managed_models:
            if shortcuts != self._saved_shortcuts:
                try:
                    shortcuts.save(self._shortcut_path)
                except OSError as exc:
                    show_message("warning", self, self.tr("Settings"), str(exc))
                    return
                self._saved_shortcuts = shortcuts
                self.agent_settings_saved.emit()
                self._show_saved()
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
