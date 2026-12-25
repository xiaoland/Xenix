from __future__ import annotations

from enum import Enum
from pathlib import Path
import sys

from PySide6.QtCore import QEvent, QPoint, Qt, QUrl
from PySide6.QtGui import QFontDatabase, QGuiApplication
from PySide6.QtQuick import QQuickView

from xenix.build_info import APP_VERSION
from xenix.edition import enterprise_label, is_enterprise
from xenix.resources import package_resource_path


_STARTUP_FONT_FILES = (
    Path("C:/Windows/Fonts/segoeui.ttf"),
    Path("C:/Windows/Fonts/seguisb.ttf"),
    Path("C:/Windows/Fonts/msyh.ttc"),
    Path("C:/Windows/Fonts/msyhbd.ttc"),
    Path("C:/Windows/Fonts/msjh.ttc"),
    Path("C:/Windows/Fonts/msjhbd.ttc"),
    Path("C:/Windows/Fonts/YuGothM.ttc"),
    Path("C:/Windows/Fonts/arial.ttf"),
)
# Per-script families, so the splash never falls back to a mismatched CJK face.
_SPLASH_FAMILIES = {
    "win32": {"latin": "Segoe UI", "sc": "Microsoft YaHei UI", "tc": "Microsoft JhengHei UI", "ja": "Yu Gothic UI"},
    "darwin": {"latin": "", "sc": "PingFang SC", "tc": "PingFang TC", "ja": "Hiragino Sans"},
}
_TRADITIONAL_MARKERS = frozenset("擇體運啟載數據庫準備記錄")
_STARTUP_FONTS_LOADED = False


class StartupStage(Enum):
    STARTING = "starting"
    PREPARING_APP_DATA = "preparing_app_data"
    LOADING_RUNTIME = "loading_runtime"
    INITIALIZING_LOGGING = "initializing_logging"
    INITIALIZING_STORAGE = "initializing_storage"
    LOADING_WORKBENCH = "loading_workbench"
    READY = "ready"


def splash_window_flags(platform: str = sys.platform) -> Qt.WindowType:
    if platform == "darwin":
        # On macOS both SplashScreen and StaysOnTop float above other apps' windows
        # (window levels 101 and 8), so a launch the user switched away from would cover their work.
        return Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint
    return Qt.WindowType.SplashScreen | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint


class StartupSplash(QQuickView):
    """Bootstrap window whose pulse is rendered independently of the GUI thread."""

    def __init__(self) -> None:
        super().__init__()
        self._stage = StartupStage.STARTING
        self._ensure_text_fonts_loaded()
        self.setFlags(splash_window_flags())
        self.setResizeMode(QQuickView.ResizeMode.SizeViewToRootObject)
        self.setSource(QUrl.fromLocalFile(str(package_resource_path("startup-splash.qml"))))
        if self.status() == QQuickView.Status.Error:
            details = "; ".join(error.toString() for error in self.errors())
            raise RuntimeError(f"Failed to load the startup splash scene: {details}")
        self.retranslate_ui()

    def show_centered(self) -> None:
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            available_geometry = screen.availableGeometry()
            self.setPosition(
                available_geometry.center()
                - QPoint(self.width() // 2, self.height() // 2)
            )
        self.show()
        self.raise_()

    def set_stage(self, stage: StartupStage) -> None:
        self._stage = stage
        self._set_stage_text(self._stage_text(stage))

    def retranslate_ui(self) -> None:
        root = self.rootObject()
        if root is not None:
            product = self.tr("Xenix")
            tagline = self.tr("The data agent for your business")
            # macOS lists the splash as an ordinary window (Dock, Mission Control) while it is up.
            self.setTitle(product)
            root.setProperty("productName", product)
            # Localized product names keep the original Xenix name beside them.
            root.setProperty("latinName", "" if product == "Xenix" else "Xenix")
            root.setProperty("tagline", tagline)
            root.setProperty("editionText", enterprise_label() if is_enterprise() else "")
            root.setProperty("versionText", self.tr("Version %1").replace("%1", APP_VERSION))
            family = _splash_family(product + tagline + enterprise_label() + self._stage_text(self._stage))
            if family:
                root.setProperty("displayFamily", family)
                root.setProperty("textFamily", family)
        self._set_stage_text(self._stage_text(self._stage))

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.LanguageChange and hasattr(self, "_stage"):
            self.retranslate_ui()
        return super().event(event)

    def _set_stage_text(self, text: str) -> None:
        root = self.rootObject()
        if root is not None:
            root.setProperty("stageText", text)

    def _stage_text(self, stage: StartupStage) -> str:
        stage_text = {
            StartupStage.STARTING: self.tr("Starting Xenix..."),
            StartupStage.PREPARING_APP_DATA: self.tr("Preparing application data..."),
            StartupStage.LOADING_RUNTIME: self.tr("Loading runtime components..."),
            StartupStage.INITIALIZING_LOGGING: self.tr("Initializing runtime logging..."),
            StartupStage.INITIALIZING_STORAGE: self.tr("Initializing local database..."),
            StartupStage.LOADING_WORKBENCH: self.tr("Loading workbench..."),
            StartupStage.READY: self.tr("Ready."),
        }
        return stage_text[stage]

    @staticmethod
    def _ensure_text_fonts_loaded() -> None:
        global _STARTUP_FONTS_LOADED
        if _STARTUP_FONTS_LOADED or QFontDatabase.families():
            _STARTUP_FONTS_LOADED = True
            return
        for font_path in _STARTUP_FONT_FILES:
            if font_path.is_file():
                QFontDatabase.addApplicationFont(str(font_path))
        _STARTUP_FONTS_LOADED = True


def _splash_family(text: str) -> str:
    families = _SPLASH_FAMILIES.get(sys.platform)
    if families is None:
        return ""
    if any("\u3040" <= ch <= "\u30ff" for ch in text):
        return families["ja"]
    if any(ch in _TRADITIONAL_MARKERS for ch in text):
        return families["tc"]
    if any("\u4e00" <= ch <= "\u9fff" for ch in text):
        return families["sc"]
    return families["latin"]
