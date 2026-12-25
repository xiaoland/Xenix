from __future__ import annotations

import threading
import time
from concurrent.futures import Future
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QApplication, QComboBox, QKeySequenceEdit, QLineEdit, QPushButton
from pytestqt.qtbot import QtBot

from xenix import __version__
from xenix.config import ensure_app_dirs, get_app_paths
from xenix.i18n import TranslationManager, resolve_startup_locale
from xenix.services.ai_settings import AISettingsService
from xenix.services.knowledge_index_service import KnowledgeIndexOverview
from xenix.services.ml.worker_settings import MLWorkerSettingsService
from xenix.ui.about_dialog import AboutDialog
from xenix.ui.conversation.shortcuts import SHORTCUT_SETTINGS_FILE, ConversationShortcuts
from xenix.ui.settings import SettingsCapabilities, SettingsDialog, SettingsEnvironment, SettingsTab


def _overview(state: str, *, unit_count: int) -> KnowledgeIndexOverview:
    return KnowledgeIndexOverview(
        keyword_state=state,
        text_vector_state=state,
        vector_configured=True,
        unit_count=unit_count,
        estimated_vector_requests=1,
        active_task_id=None,
        active_task_status=None,
        error_code=None,
    )


def _build_dialog(
    *,
    qapp: QApplication,
    monkeypatch,
    tmp_path: Path,
    index_service,
) -> SettingsDialog:
    monkeypatch.setenv("XENIX_APP_HOME", str(tmp_path / "xenix-home"))
    paths = ensure_app_dirs(get_app_paths())
    dialog = SettingsDialog(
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
    return dialog


def test_settings_controls_have_stable_unique_semantic_identities(
    monkeypatch,
    tmp_path: Path,
    qapp: QApplication,
    qtbot: QtBot,
) -> None:
    from tests.support.ui_queries import find_control

    dialog = _build_dialog(
        qapp=qapp,
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        index_service=None,
    )
    qtbot.addWidget(dialog)
    expected_ids = (
        "settings.general.language",
        "settings.about.open",
        "settings.save",
        "settings.knowledge.ocr.setup",
        "settings.knowledge.indexes.rebuild",
        "settings.ml-workers.add-ssh",
        "settings.llm.provider.selector",
        "settings.llm.provider.add",
        "settings.llm.provider.remove",
        "settings.llm.provider.api-key",
        "settings.embedding.model",
        "settings.llm.default-model",
    )
    for semantic_id in expected_ids:
        assert find_control(dialog, semantic_id) is not None
    dialog.show()
    assert dialog.height() >= 500
    dialog.show_tab(SettingsTab.ML_WORKERS)
    assert not find_control(dialog, "settings.save").isVisible()
    dialog.show_tab(SettingsTab.AI)
    assert find_control(dialog, "settings.save").isVisible()
    dialog.close()
    dialog.shutdown()


def test_shortcut_tab_records_and_persists_a_key_combination(
    monkeypatch, tmp_path: Path, qapp: QApplication, qtbot: QtBot,
) -> None:
    dialog = _build_dialog(qapp=qapp, monkeypatch=monkeypatch, tmp_path=tmp_path, index_service=None)
    qtbot.addWidget(dialog)
    dialog.show_tab(SettingsTab.SHORTCUTS)
    shortcut = dialog._shortcut_settings.alternate_editor
    shortcut.setFocus()
    qtbot.keyClick(shortcut, Qt.Key.Key_Return, Qt.KeyboardModifier.AltModifier)
    qtbot.waitUntil(lambda: dialog._shortcut_settings.current_settings().alternate == "Alt+Return")

    with qtbot.waitSignal(dialog.agent_settings_saved):
        dialog._save_button.click()

    assert ConversationShortcuts.load(get_app_paths().config / SHORTCUT_SETTINGS_FILE) == ConversationShortcuts(
        send="Return", alternate="Alt+Return",
    )
    dialog.close()
    dialog.shutdown()


def test_managed_shortcuts_show_conflicts_and_only_save_explicit_changes(qapp, app_paths, qtbot):
    dialog = SettingsDialog(
        SettingsEnvironment(
            app_paths,
            app_paths.logs / "xenix.log",
            app_paths.state / "xenix.db",
            TranslationManager(qapp, app_paths),
        ),
        AISettingsService(app_paths),
        MLWorkerSettingsService(app_paths),
        SettingsCapabilities(managed_models=True),
    )
    qtbot.addWidget(dialog)
    dialog.show()
    editor = dialog._shortcut_settings
    path = app_paths.config / SHORTCUT_SETTINGS_FILE
    try:
        assert not dialog._save_button.isEnabled() and not editor.defaults.isVisible()
        editor.alternate_editor.setKeySequence(editor.send_editor.keySequence())
        assert dialog._feedback.text() and not dialog._save_button.isEnabled()
        editor.alternate_editor.setKeySequence(QKeySequence("Alt+Return"))
        assert not dialog._feedback.text() and dialog._save_button.isEnabled()
        dialog._save_button.click()
        assert dialog._feedback.isVisible() and dialog._feedback.text() == dialog.tr("Saved")
        assert not dialog._save_button.isEnabled()
        editor.defaults.click()
        assert editor.current_settings() == ConversationShortcuts()
        assert not dialog._feedback.text()
        assert ConversationShortcuts.load(path).alternate == "Alt+Return"
        dialog.show_tab(SettingsTab.KNOWLEDGE_BASE)
        assert not dialog._save_button.isVisible()
        dialog.show_tab(SettingsTab.SHORTCUTS)
        dialog._save_button.click()
        assert ConversationShortcuts.load(path) == ConversationShortcuts()
    finally:
        dialog.shutdown()


def test_settings_dialog_opens_before_index_status_finishes(
    monkeypatch,
    tmp_path: Path,
    qapp: QApplication,
    qtbot: QtBot,
) -> None:
    class BlockingIndexes:
        def __init__(self) -> None:
            self.entered = threading.Event()
            self.release = threading.Event()
            self.calls = 0
            self.thread_id: int | None = None

        def request_status(self) -> Future[KnowledgeIndexOverview]:
            future: Future[KnowledgeIndexOverview] = Future()
            self.calls += 1

            def complete() -> None:
                if not future.set_running_or_notify_cancel():
                    return
                self.thread_id = threading.get_ident()
                self.entered.set()
                if not self.release.wait(timeout=3):
                    future.set_exception(
                        TimeoutError("Index status test release timed out.")
                    )
                    return
                future.set_result(_overview("ready", unit_count=67))

            threading.Thread(target=complete, daemon=True).start()
            return future

    indexes = BlockingIndexes()
    main_thread_id = threading.get_ident()
    dialog = _build_dialog(
        qapp=qapp,
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        index_service=indexes,
    )
    qtbot.addWidget(dialog)
    try:
        assert indexes.calls == 0

        dialog.show()
        qapp.processEvents()
        assert indexes.calls == 0
        dialog.show_tab(SettingsTab.KNOWLEDGE_BASE)

        qtbot.waitUntil(indexes.entered.is_set, timeout=3_000)
        assert dialog.isVisible()
        assert indexes.calls == 1
        assert indexes.thread_id != main_thread_id
        assert dialog._index_status._hint.isVisible() and dialog._index_status._hint.text() == dialog.tr(
            "Checking Knowledge index status"
        )
        assert not dialog._index_status._rebuild_button.isEnabled()

        indexes.release.set()
        qtbot.waitUntil(dialog._index_status._rebuild_button.isEnabled, timeout=3_000)
        assert dialog.tr("Ready") in dialog._index_status._status_label.text()
    finally:
        indexes.release.set()
        dialog.close()
        dialog.shutdown()


def test_settings_dialog_discards_status_from_previous_activation(
    monkeypatch,
    tmp_path: Path,
    qapp: QApplication,
    qtbot: QtBot,
) -> None:
    class SequencedIndexes:
        def __init__(self) -> None:
            self.entered = (threading.Event(), threading.Event())
            self.release = (threading.Event(), threading.Event())
            self._lock = threading.Lock()
            self.calls = 0
            self.in_flight = 0
            self.max_in_flight = 0

        def request_status(self) -> Future[KnowledgeIndexOverview]:
            future: Future[KnowledgeIndexOverview] = Future()
            with self._lock:
                call_index = self.calls
                self.calls += 1

            def complete() -> None:
                if not future.set_running_or_notify_cancel():
                    return
                with self._lock:
                    self.in_flight += 1
                    self.max_in_flight = max(self.max_in_flight, self.in_flight)
                self.entered[call_index].set()
                try:
                    if not self.release[call_index].wait(timeout=3):
                        future.set_exception(
                            TimeoutError("Index status test release timed out.")
                        )
                        return
                    if call_index == 0:
                        result = _overview("needs_attention", unit_count=0)
                    else:
                        result = _overview("ready", unit_count=67)
                finally:
                    with self._lock:
                        self.in_flight -= 1
                future.set_result(result)

            threading.Thread(target=complete, daemon=True).start()
            return future

    indexes = SequencedIndexes()
    dialog = _build_dialog(
        qapp=qapp,
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        index_service=indexes,
    )
    qtbot.addWidget(dialog)
    try:
        dialog.show_tab(SettingsTab.KNOWLEDGE_BASE)
        dialog.show()
        qtbot.waitUntil(indexes.entered[0].is_set, timeout=3_000)

        dialog.hide()
        qtbot.waitUntil(lambda: not dialog.isVisible(), timeout=3_000)
        dialog.show()
        qtbot.waitUntil(dialog.isVisible, timeout=3_000)
        qapp.processEvents()  # Deliver the zero-delay refresh while the first read is blocked.
        assert indexes.calls == 1

        indexes.release[0].set()
        qtbot.waitUntil(indexes.entered[1].is_set, timeout=3_000)
        assert dialog.tr("Needs attention") not in dialog._index_status._status_label.text()
        assert not dialog._index_status._rebuild_button.isEnabled()

        indexes.release[1].set()
        qtbot.waitUntil(dialog._index_status._rebuild_button.isEnabled, timeout=3_000)
        assert indexes.calls == 2
        assert indexes.max_in_flight == 1
        assert dialog.tr("Ready") in dialog._index_status._status_label.text()
    finally:
        for release in indexes.release:
            release.set()
        dialog.close()
        dialog.shutdown()


def test_settings_dialog_shutdown_does_not_wait_for_running_index_status(
    monkeypatch,
    tmp_path: Path,
    qapp: QApplication,
    qtbot: QtBot,
) -> None:
    class ObservedFuture(Future[KnowledgeIndexOverview]):
        def __init__(self) -> None:
            super().__init__()
            self.cancel_calls = 0

        def cancel(self) -> bool:
            self.cancel_calls += 1
            return super().cancel()

    class RunningIndexes:
        def __init__(self) -> None:
            self.future = ObservedFuture()
            assert self.future.set_running_or_notify_cancel()
            self.calls = 0

        def request_status(self) -> Future[KnowledgeIndexOverview]:
            self.calls += 1
            return self.future

    indexes = RunningIndexes()
    dialog = _build_dialog(
        qapp=qapp,
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        index_service=indexes,
    )
    qtbot.addWidget(dialog)
    fallback = threading.Timer(
        1.0,
        indexes.future.set_result,
        args=(_overview("ready", unit_count=67),),
    )
    fallback.daemon = True
    try:
        dialog.show_tab(SettingsTab.KNOWLEDGE_BASE)
        dialog.show()
        qtbot.waitUntil(lambda: indexes.calls == 1, timeout=3_000)

        started = time.perf_counter()
        dialog.shutdown()
        elapsed = time.perf_counter() - started

        assert elapsed < 0.25
        assert indexes.future.cancel_calls == 1
        assert not indexes.future.done()
    finally:
        fallback.cancel()
        if not indexes.future.done():
            indexes.future.set_result(_overview("ready", unit_count=67))
        dialog.close()
        dialog.shutdown()


def test_about_keeps_local_paths_behind_diagnostics_and_preserves_update_action(qtbot, app_paths):
    log = app_paths.logs / "xenix.log"
    dialog = AboutDialog(paths=app_paths, log_path=log, db_path=app_paths.state / "xenix.db")
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog._version.isVisible() and __version__ in dialog._version.text()
    assert not dialog._details.isVisible()
    with qtbot.waitSignal(dialog.software_update_requested):
        dialog._check_updates_button.click()
    dialog.set_update_operation_active(True)
    dialog._details_button.click()
    assert not dialog._check_updates_button.isEnabled()
    assert dialog._open_logs_button.isVisible()
    assert any(w.text() == str(log) and w.isReadOnly() and w.isVisible() for w in dialog.findChildren(QLineEdit))
    dialog._details_button.click()
    assert not dialog._open_logs_button.isVisible()


def test_about_links_the_website_and_opens_diagnostics_downwards(qtbot, app_paths):
    deep = app_paths.state.joinpath(*(["a-rather-long-folder-name"] * 8), "xenix.db")
    dialog = AboutDialog(paths=app_paths, log_path=app_paths.logs / "xenix.log", db_path=deep)
    qtbot.addWidget(dialog)
    dialog.show()
    assert 'href="https://xenix.cn"' in dialog._website.text() and dialog._website.openExternalLinks()
    width = dialog.width()
    dialog._details_button.click()
    assert dialog._details.isVisible() and dialog.width() == width
    dialog._details_button.click()
    assert dialog.width() == width


@pytest.mark.parametrize("managed", [True, False])
def test_language_switch_updates_open_settings_and_persists(qapp, app_paths, qtbot, managed):
    from tests.support.ui_queries import find_control

    manager = TranslationManager(qapp, app_paths)
    dialog = SettingsDialog(
        SettingsEnvironment(
            app_paths,
            app_paths.logs / "xenix.log",
            app_paths.state / "xenix.db",
            manager,
        ),
        AISettingsService(app_paths),
        MLWorkerSettingsService(app_paths),
        SettingsCapabilities(managed_models=managed),
    )
    qtbot.addWidget(dialog)
    dialog.show()
    languages = find_control(dialog, "settings.general.language", QComboBox)
    save = find_control(dialog, "settings.save", QPushButton)
    steer = find_control(dialog, "settings.shortcuts.alternate", QKeySequenceEdit)
    custom = QKeySequence("Alt+Return")
    steer.setKeySequence(custom)
    try:
        for code, name, label, attachments in (
            ("zh_TW", "繁體中文", "儲存", "3 個附件"),
            ("ja_JP", "日本語", "保存", "添付ファイル 3 件"),
            ("zh_CN", "简体中文", "保存", "3 个附件"),
            ("en_US", "English", "Save", "3 attachment(s)"),
        ):
            index = languages.findData(code)
            assert index >= 0 and languages.itemText(index) == name
            languages.setCurrentIndex(index)
            assert save.text() == label and manager.current_locale() == code
            assert steer.keySequence() == custom
            assert steer.findChild(QLineEdit).text() == custom.toString(QKeySequence.SequenceFormat.NativeText)
            assert qapp.translate("MessageQueuePanel", "%n attachment(s)", None, 3) == attachments
            assert resolve_startup_locale(app_paths, system_locale="de_DE") == code
    finally:
        dialog.shutdown()
        manager.set_locale("en_US", persist=False)


@pytest.mark.parametrize(("system", "expected"), [
    ("zh-Hant", "zh_TW"), ("zh-HK", "zh_TW"), ("zh_MO", "zh_TW"), ("zh-Hans", "zh_CN"),
    ("zh-SG", "zh_CN"), ("ja", "ja_JP"), ("ja-JP", "ja_JP"), ("fr_FR", "en_US"),
])
def test_first_launch_follows_system_language(app_paths, system, expected):
    assert resolve_startup_locale(app_paths, system_locale=system) == expected


def test_locale_follows_the_active_application_translator(qapp, app_paths):
    first, other = TranslationManager(qapp, app_paths), TranslationManager(qapp, app_paths)
    try:
        first.set_locale("ja_JP", persist=False)
        other.set_locale("zh_TW", persist=False)
        assert first.current_locale() == "zh_TW"
        first.set_locale("ja_JP", persist=False)
        assert qapp.translate("ConsumerAccountButton", "My account") == "マイアカウント"
    finally:
        first.set_locale("en_US", persist=False)
