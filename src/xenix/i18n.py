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


def _language_and_script(name: str) -> tuple[QLocale.Language, QLocale.Script]:
    locale = QLocale(name)
    return locale.language(), locale.script()


# Regional variants share a catalog when they use the same script.
_CATALOGS = {_language_and_script(code): code for code in SUPPORTED_LOCALES}


def normalize_locale(locale_name: str | None) -> str | None:
    return _CATALOGS.get(_language_and_script(locale_name.strip())) if locale_name else None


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


def resolve_startup_locale(paths: AppPaths) -> str:
    stored_locale = read_saved_locale(paths)
    if stored_locale is not None:
        return stored_locale

    # On macOS PySide6 can report "C" for QLocale.system() even with a Chinese UI.
    for language in QLocale().uiLanguages():
        if code := normalize_locale(language):
            return code
    return DEFAULT_LOCALE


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

    def _load_app_translation(self, locale_code: str) -> QTranslator:
        # Plain compiled translators only: Qt also translates from its QML loader thread,
        # where a Python-side override would wait for the GIL the startup thread holds.
        translation_path = translation_file_path(locale_code)
        if not translation_path.exists():
            raise FileNotFoundError(f"Translation file not found: {translation_path}")
        translator = QTranslator()
        if not translator.load(str(translation_path)):
            raise RuntimeError(f"Unable to load translation file '{translation_path}'.")
        translator.setParent(self._app)
        return translator

    def set_locale(self, locale_code: str, *, persist: bool = True) -> bool:
        resolved_locale = normalize_locale(locale_code)
        if resolved_locale is None:
            raise ValueError(f"Unsupported locale '{locale_code}'.")

        app_key = id(self._app)
        active_locale, active_translators = self._active_translators.get(app_key, (DEFAULT_LOCALE, ()))
        # macOS English still loads Xenix's own English file: it carries the app menu's current wording.
        own_english = sys.platform == "darwin"
        if resolved_locale == active_locale and (app_key in self._active_translators or not own_english):
            if persist:
                write_saved_locale(self._paths, resolved_locale)
            return False

        next_translators: tuple[QTranslator, ...] = ()
        if resolved_locale != DEFAULT_LOCALE:
            next_translator = self._load_app_translation(resolved_locale)
            qt_translator = load_qt_translation(self._app, resolved_locale)
            next_translators = (qt_translator, next_translator)
        elif own_english:
            next_translators = (self._load_app_translation(resolved_locale),)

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
