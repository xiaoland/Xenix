from pathlib import Path
from unittest.mock import Mock

from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QKeySequenceEdit, QLineEdit, QPushButton, QSpinBox,
)
from pytestqt.qtbot import QtBot

from xenix.config import ensure_app_dirs, get_app_paths
from xenix.i18n import TranslationManager
from xenix.services.ai_settings import (
    AIConversationSettingsSource, AIEmbeddingSettingsSource, AISettings, AISettingsService,
    KnowledgeEmbeddingSettings,
)
from xenix.services.embedding_service import (
    EmbeddingSettings,
    EmbeddingSettingsService,
    embedding_profile_from_settings,
)
from xenix.services.knowledge_index_service import KnowledgeIndexService
from xenix.services.knowledge_semantic_service import KnowledgeSemanticService
from xenix.services.llm import LLMProviderConfig, LLMService, LLMSettings, LLMSettingsService
from xenix.services.ml.worker_settings import MLWorkerSettingsService
from xenix.ui.conversation.shortcuts import SHORTCUT_SETTINGS_FILE, ConversationShortcuts
from xenix.ui.settings import SettingsCapabilities, SettingsDialog, SettingsEnvironment, SettingsTab
from tests.support.ui_queries import find_control


def test_vector_profile_tracks_normalized_endpoint_and_identity_but_ignores_transport_settings():
    profile = embedding_profile_from_settings(EmbeddingSettings(base_url="https://example.org/v1"))
    same = EmbeddingSettings(
        base_url="https://EXAMPLE.org:443/v1/", api_key="rotated", enabled=True, batch_size=3, timeout_seconds=10,
    )
    assert embedding_profile_from_settings(same) == profile
    for change in ({"base_url": "https://example.org/v2"}, {"provider_key": "other"}, {"dimensions": 512}):
        changed = EmbeddingSettings.model_validate(same.model_dump() | change)
        assert embedding_profile_from_settings(changed).profile_fingerprint != profile.profile_fingerprint


class Indexes:
    def __init__(self) -> None:
        self.enqueued: list[tuple[tuple[str, ...], str]] = []
        self.needs_vector_rebuild = Mock(return_value=True)

    def enqueue_rebuild(self, kinds, *, trigger):
        self.enqueued.append((tuple(str(kind) for kind in kinds), trigger))
        return 1


def test_conversation_settings_and_shortcuts_save_with_unavailable_knowledge_storage(
    monkeypatch, tmp_path: Path, qapp: QApplication, qtbot: QtBot,
) -> None:
    monkeypatch.setenv("XENIX_APP_HOME", str(tmp_path / "xenix-home"))
    paths = ensure_app_dirs(get_app_paths())
    settings = AISettingsService(paths)
    settings.save(AISettings(
        providers=[LLMProviderConfig(models=["first", "second"], embedding_models=["vectors"])],
        knowledge=KnowledgeEmbeddingSettings(enabled=True, fq_model_key="openai/vectors"),
    ))
    database = Mock(side_effect=OSError("Knowledge database unavailable"))
    semantic = KnowledgeSemanticService(database, embedding_service=Mock(), vector_store=Mock())
    indexes = KnowledgeIndexService(
        session_factory=database, semantic_service=semantic, embedding_service=Mock(),
        embedding_settings_source=AIEmbeddingSettingsSource(settings), scheduler=Mock(),
    )
    errors = Mock()
    monkeypatch.setattr("xenix.ui.settings.dialog.report_exception", errors)
    monkeypatch.setattr("xenix.ui.settings.index_status.report_exception", errors)
    dialog = SettingsDialog(
        SettingsEnvironment(
            paths,
            paths.logs / "xenix.log",
            paths.state / "xenix.db",
            TranslationManager(qapp, paths),
        ),
        settings,
        MLWorkerSettingsService(paths),
        SettingsCapabilities(knowledge_index=indexes),
    )
    qtbot.addWidget(dialog)
    agent_saved = QSignalSpy(dialog.agent_settings_saved)
    embedding_saved = QSignalSpy(dialog.embedding_settings_saved)
    save = find_control(dialog, "settings.save", QPushButton)
    try:
        dialog.show_tab(SettingsTab.CONVERSATION)
        dialog.show()
        qapp.processEvents()
        model = find_control(dialog, "settings.llm.default-model", QComboBox)
        model.setCurrentIndex(model.findData("openai/second"))
        save.click()
        assert settings.load().conversation.default_fq_model_key == "openai/second"

        dialog.show_tab(SettingsTab.SHORTCUTS)
        steer = find_control(dialog, "settings.shortcuts.alternate", QKeySequenceEdit)
        steer.setKeySequence(QKeySequence("Alt+Return"))
        save.click()
        assert ConversationShortcuts.load(paths.config / SHORTCUT_SETTINGS_FILE).alternate == "Alt+Return"
        qapp.processEvents()
        database.assert_not_called()
        errors.assert_not_called()
        assert agent_saved.count() == 2
        assert embedding_saved.count() == 0

        dialog.show_tab(SettingsTab.KNOWLEDGE_BASE)
        find_control(dialog, "settings.embedding.dimensions", QSpinBox).setValue(128)
        save.click()
        database.assert_called_once_with()
        errors.assert_called_once()
        assert settings.load().knowledge.dimensions is None
        assert embedding_saved.count() == 0
    finally:
        dialog.close()
        dialog.shutdown()
        indexes.shutdown()


def test_first_embedding_selection_uses_existing_content_and_remembers_compatible_space(
    monkeypatch, tmp_path: Path, qapp: QApplication, qtbot: QtBot,
) -> None:
    monkeypatch.setenv("XENIX_APP_HOME", str(tmp_path / "xenix-home"))
    paths = ensure_app_dirs(get_app_paths())
    settings = AISettingsService(paths)
    default_model = EmbeddingSettings().model
    settings.save(AISettings(providers=[LLMProviderConfig(embedding_models=[default_model])]))
    indexes = Indexes()
    dialog = SettingsDialog(
        SettingsEnvironment(
            paths,
            paths.logs / "xenix.log",
            paths.state / "xenix.db",
            TranslationManager(qapp, paths),
        ),
        settings,
        MLWorkerSettingsService(paths),
        SettingsCapabilities(knowledge_index=indexes),
    )
    qtbot.addWidget(dialog)
    confirm = Mock(return_value="later")
    monkeypatch.setattr(dialog, "_confirm_embedding_compatibility_change", confirm)
    refresh = Mock()
    monkeypatch.setattr(dialog._index_status, "refresh", refresh)
    agent_saved = QSignalSpy(dialog.agent_settings_saved)
    embedding_saved = QSignalSpy(dialog.embedding_settings_saved)
    model = find_control(dialog, "settings.embedding.model", QComboBox)
    enabled = find_control(dialog, "settings.embedding.enabled", QCheckBox)
    dimensions = find_control(dialog, "settings.embedding.dimensions", QSpinBox)
    batch = find_control(dialog, "settings.embedding.batch-size", QSpinBox)
    save = find_control(dialog, "settings.save", QPushButton)
    try:
        model.setCurrentIndex(model.findData(f"openai/{default_model}"))
        enabled.setChecked(True)
        save.click()
        confirm.assert_called_once()
        assert settings.load().knowledge.enabled
        assert indexes.enqueued == []
        first_profile = embedding_profile_from_settings(settings.load().embedding_settings())
        indexes.needs_vector_rebuild.assert_called_once_with(first_profile)
        indexes.needs_vector_rebuild.reset_mock()
        confirm.reset_mock()

        enabled.setChecked(False)
        save.click()
        assert not settings.load().knowledge.enabled
        indexes.needs_vector_rebuild.assert_not_called()
        indexes.needs_vector_rebuild.return_value = False
        enabled.setChecked(True)
        save.click()
        indexes.needs_vector_rebuild.assert_called_once_with(first_profile)
        indexes.needs_vector_rebuild.reset_mock()
        assert refresh.call_count == 3
        refresh.reset_mock()
        batch.setValue(batch.value() + 1)
        save.click()
        find_control(dialog, "settings.llm.provider.api-key", QLineEdit).setText("new-key")
        save.click()
        assert settings.load().embedding_settings().api_key == "new-key"
        assert embedding_saved.count() == 5
        refresh.assert_not_called()
        indexes.needs_vector_rebuild.assert_not_called()
        confirm.assert_not_called()
        indexes.needs_vector_rebuild.return_value = True
        dimensions.setValue(256)
        save.click()
        confirm.assert_called_once()
        assert settings.load().knowledge.dimensions == 256
        confirm.reset_mock()
        indexes.needs_vector_rebuild.return_value = False
        dimensions.setValue(512)
        save.click()
        confirm.assert_not_called()
        assert settings.load().knowledge.dimensions == 512
        assert indexes.enqueued == []
        assert agent_saved.count() == 0
    finally:
        dialog.close()
        dialog.shutdown()


def _legacy_settings(paths) -> tuple[LLMProviderConfig, EmbeddingSettingsService, EmbeddingSettings]:
    chat_provider = LLMProviderConfig(
        key="openai",
        base_url="https://chat.example.test",
        api_key="fake-chat-key",
        models=["chat", "title"],
        embedding_models=["namespace/meaning-v2"],
    )
    LLMSettingsService(paths).save(LLMSettings(
        providers=[chat_provider],
        default_fq_model_key="openai/chat",
        thread_title_fq_model_key="openai/title",
    ))
    embedding = EmbeddingSettings(
        enabled=True,
        base_url="https://embedding.example.test",
        api_key="fake-embedding-key",
        model="meaning-v1",
        dimensions=64,
        batch_size=10,
        timeout_seconds=60,
    )
    legacy_embeddings = EmbeddingSettingsService(paths)
    legacy_embeddings.save(embedding)
    return chat_provider, legacy_embeddings, embedding


def test_embedding_model_change_requires_user_confirmation_before_rebuild(
    monkeypatch,
    tmp_path: Path,
    qapp: QApplication,
    qtbot: QtBot,
) -> None:
    monkeypatch.setenv("XENIX_APP_HOME", str(tmp_path / "xenix-home"))
    paths = ensure_app_dirs(get_app_paths())
    chat_provider, legacy_embeddings, embedding = _legacy_settings(paths)
    settings = AISettingsService(paths)
    llm = LLMService(AIConversationSettingsSource(settings))
    embeddings = AIEmbeddingSettingsSource(settings)

    assert embeddings.load() == embedding
    before = embedding_profile_from_settings(embedding).profile_fingerprint
    assert embedding_profile_from_settings(embeddings.load()).profile_fingerprint == before
    indexes = Indexes()
    dialog = SettingsDialog(
        SettingsEnvironment(
            paths,
            paths.logs / "xenix.log",
            paths.state / "xenix.db",
            TranslationManager(qapp, paths),
        ),
        settings,
        MLWorkerSettingsService(paths),
        SettingsCapabilities(knowledge_index=indexes),
    )
    qtbot.addWidget(dialog)

    title = find_control(dialog, "settings.llm.thread-title-model", QComboBox)
    model = find_control(dialog, "settings.embedding.model", QComboBox)
    provider_url = find_control(dialog, "settings.llm.provider.base-url", QLineEdit)
    save_button = find_control(dialog, "settings.save", QPushButton)

    try:
        dialog.show_tab(SettingsTab.CONVERSATION)
        assert title.currentData() == "openai/title"
        assert [title.itemData(i) for i in range(title.count())] == ["", "openai/chat", "openai/title"]
        dialog.show_tab(SettingsTab.KNOWLEDGE_BASE)
        assert model.currentData() == "embedding/meaning-v1"
        assert [model.itemData(i) for i in range(model.count())] == [
            "", "openai/namespace/meaning-v2", "embedding/meaning-v1",
        ]
        save_button.click()
        assert settings.settings_path.exists()
        assert embedding_profile_from_settings(embeddings.load()).profile_fingerprint == before
        assert indexes.enqueued == []

        monkeypatch.setattr(
            dialog,
            "_confirm_embedding_compatibility_change",
            lambda: "rebuild",
        )
        model.setCurrentIndex(model.findData("openai/namespace/meaning-v2"))
        save_button.click()

        assert embeddings.load().model == "namespace/meaning-v2"
        assert embeddings.load().api_key == chat_provider.api_key
        assert llm.thread_title_fq_model_key() == "openai/title"
        assert indexes.enqueued == [(("text_vector",), "settings_change")]

        monkeypatch.setattr(
            dialog,
            "_confirm_embedding_compatibility_change",
            lambda: "cancel",
        )
        dialog.show_tab(SettingsTab.AI)
        provider_url.setText("https://edited.example.test")
        default_model = find_control(dialog, "settings.llm.default-model", QComboBox)
        default_model.setCurrentIndex(default_model.findData("openai/title"))
        save_button.click()

        assert settings.load().conversation.default_fq_model_key == "openai/chat"
        assert embeddings.load().base_url == chat_provider.base_url
        assert legacy_embeddings.load() == embedding
        monkeypatch.setattr(dialog, "_confirm_embedding_compatibility_change", lambda: "later")
        save_button.click()
        assert settings.load().conversation.default_fq_model_key == "openai/title"
        assert embeddings.load().base_url == "https://edited.example.test"
        assert indexes.enqueued == [(("text_vector",), "settings_change")]
    finally:
        dialog.close()
