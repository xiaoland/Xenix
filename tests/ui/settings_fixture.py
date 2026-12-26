from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from xenix.config import ensure_app_dirs, get_app_paths
from xenix.i18n import TranslationManager
from xenix.services.ai_settings import AISettingsService
from xenix.services.knowledge_indexes import KnowledgeIndexRequests
from xenix.services.ml.worker_settings import MLWorkerSettingsService
from xenix.ui.settings import SettingsCapabilities, SettingsDialog, SettingsEnvironment


def build_settings_dialog(
    *,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    index_service: KnowledgeIndexRequests | None,
) -> SettingsDialog:
    monkeypatch.setenv("XENIX_APP_HOME", str(tmp_path / "xenix-home"))
    paths = ensure_app_dirs(get_app_paths())
    return SettingsDialog(
        SettingsEnvironment(
            paths,
            paths.logs / "xenix.log",
            paths.state / "xenix.db",
            TranslationManager(qapp, paths),
        ),
        AISettingsService(paths),
        MLWorkerSettingsService(paths),
        SettingsCapabilities(knowledge_index=index_service),
    )
