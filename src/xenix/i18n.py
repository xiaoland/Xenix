from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import ClassVar

from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
from PySide6.QtWidgets import QApplication

from .config import AppPaths, package_root

LOGGER = logging.getLogger("xenix.i18n")

DEFAULT_LOCALE = "en_US"
# Keep each option readable to its speakers even when the active language is unfamiliar.
LANGUAGE_NAMES = {"en_US": "English", "zh_CN": "简体中文", "zh_TW": "繁體中文", "ja_JP": "日本語"}
SUPPORTED_LOCALES = tuple(LANGUAGE_NAMES)
LOCALE_CONFIG_NAME = "locale.json"
TRANSLATION_BASENAME = "xenix"


def locale_config_path(paths: AppPaths) -> Path:
    return paths.config / LOCALE_CONFIG_NAME


def translation_file_path(locale_code: str) -> Path:
    return package_root() / "translations" / f"{TRANSLATION_BASENAME}_{locale_code}.qm"


def load_qt_translation(app: QApplication, locale_code: str) -> QTranslator:
    directory = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    translator = QTranslator(app)
    if not translator.load(f"qtbase_{locale_code}", directory):
        translator.deleteLater()
        raise RuntimeError(f"Unable to load Qt widgets translation for '{locale_code}' from '{directory}'.")
    return translator


class _MacAppMenuText(QTranslator):
    """Names the app menu's settings item the way current macOS does; Qt's own string still says Preferences."""

    def __init__(self, settings: str, parent: QApplication) -> None:
        super().__init__(parent)
        self._settings = settings

    def translate(self, context: str, source_text: str, disambiguation: str | None = None, n: int = -1) -> str | None:
        if context == "MAC_APPLICATION_MENU" and source_text == "Preferences...":
            return self._settings
        return None

    def isEmpty(self) -> bool:  # noqa: N802 - Qt override
        return False


def normalize_locale(locale_name: str | None) -> str | None:
    if not locale_name:
        return None

    language, *tags = locale_name.strip().split(".", 1)[0].replace("-", "_").lower().split("_")
    if language == "en":
        return "en_US"
    if language == "ja":
        return "ja_JP"
    if language == "zh":
        if "hans" in tags:
            return "zh_CN"
        if {"hant", "tw", "hk", "mo"}.intersection(tags):
            return "zh_TW"
        return "zh_CN"
    return None


def read_saved_locale(paths: AppPaths) -> str | None:
    config_path = locale_config_path(paths)
    if not config_path.exists():
        return None

    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        LOGGER.warning("Unable to read locale preference from %s", config_path, exc_info=True)
        return None

    return normalize_locale(str(payload.get("locale"))) if isinstance(payload, dict) else None


def write_saved_locale(paths: AppPaths, locale_code: str) -> None:
    resolved_locale = normalize_locale(locale_code)
    if resolved_locale is None:
        raise ValueError(f"Unsupported locale '{locale_code}'.")

    config_path = locale_config_path(paths)
    config_path.write_text(
        json.dumps({"locale": resolved_locale}, indent=2, ensure_ascii=True) + "\n",
        encoding="utf-8",
    )


def resolve_startup_locale(paths: AppPaths, *, system_locale: str | None = None) -> str:
    stored_locale = read_saved_locale(paths)
    if stored_locale is not None:
        return stored_locale

    resolved_system_locale = normalize_locale(system_locale or QLocale.system().name())
    return resolved_system_locale or DEFAULT_LOCALE


class TranslationManager:
    # QTranslator installs are QApplication-global, not per-manager. Track the
    # live translator by app id so managers sharing one QApplication (windows,
    # tests) replace each other's translator instead of leaking stale installs.
    _active_translators: ClassVar[dict[int, tuple[str, tuple[QTranslator, ...]]]] = {}

    def __init__(self, app: QApplication, paths: AppPaths) -> None:
        self._app = app
        self._paths = paths

    def initialize(self) -> str:
        locale_code = resolve_startup_locale(self._paths)
        self.set_locale(locale_code, persist=False)
        return locale_code

    def current_locale(self) -> str:
        active = self._active_translators.get(id(self._app))
        return active[0] if active else DEFAULT_LOCALE

    def supported_locales(self) -> tuple[str, ...]:
        return SUPPORTED_LOCALES

    def set_locale(self, locale_code: str, *, persist: bool = True) -> bool:
        resolved_locale = normalize_locale(locale_code)
        if resolved_locale is None:
            raise ValueError(f"Unsupported locale '{locale_code}'.")

        app_key = id(self._app)
        active_locale, active_translators = self._active_translators.get(app_key, (DEFAULT_LOCALE, ()))
        mac_menu = sys.platform == "darwin"
        if resolved_locale == active_locale and (app_key in self._active_translators or not mac_menu):
            if persist:
                write_saved_locale(self._paths, resolved_locale)
            return False

        next_translators: tuple[QTranslator, ...] = ()
        if resolved_locale != DEFAULT_LOCALE:
            translation_path = translation_file_path(resolved_locale)
            if not translation_path.exists():
                raise FileNotFoundError(f"Translation file not found: {translation_path}")
            next_translator = QTranslator()
            if not next_translator.load(str(translation_path)):
                raise RuntimeError(f"Unable to load translation file '{translation_path}'.")
            qt_translator = load_qt_translation(self._app, resolved_locale)
            next_translator.setParent(self._app)
            next_translators = (qt_translator, next_translator)
        if mac_menu:
            # Installed last so it wins over Qt's own app menu translation.
            settings = next_translators[-1].translate("AppCommands", "Settings…") if next_translators else ""
            next_translators += (_MacAppMenuText(settings or "Settings…", self._app),)

        for translator in active_translators:
            self._app.removeTranslator(translator)
            translator.deleteLater()
        self._active_translators.pop(app_key, None)
        for translator in next_translators:
            self._app.installTranslator(translator)
        if next_translators:
            self._active_translators[app_key] = (resolved_locale, next_translators)

        if persist:
            write_saved_locale(self._paths, resolved_locale)
        return True
