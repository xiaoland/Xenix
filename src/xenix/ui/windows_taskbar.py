from PySide6.QtCore import QEvent, QObject, QRect, QSettings, QSize, Qt
from PySide6.QtGui import QIcon, QIconEngine, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QStyle

from ..resources import package_resource_path


def _dark_taskbar() -> bool:
    settings = QSettings(
        r"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        QSettings.Format.NativeFormat,
    )
    return settings.value("SystemUsesLightTheme", 1) == 0


class _DarkTaskbarIcon(QIconEngine):
    def __init__(self, default: QIcon) -> None:
        super().__init__()
        self._default = default
        self._on_dark = QIcon(str(package_resource_path("app-icon-on-dark.svg")))

    def clone(self) -> "_DarkTaskbarIcon":
        return _DarkTaskbarIcon(self._default)

    def _source(self, size: QSize) -> QIcon:
        # Qt requests the small caption icon and large taskbar icon in logical pixels.
        caption_size = QApplication.style().pixelMetric(QStyle.PixelMetric.PM_SmallIconSize)
        return self._default if size.width() <= caption_size else self._on_dark

    def scaledPixmap(self, size: QSize, mode: QIcon.Mode, state: QIcon.State, scale: float) -> QPixmap:
        return self._source(size).pixmap(size, scale, mode, state)

    def paint(self, painter: QPainter, rect: QRect, mode: QIcon.Mode, state: QIcon.State) -> None:
        self._source(rect.size()).paint(painter, rect, Qt.AlignmentFlag.AlignCenter, mode, state)


class WindowsTaskbarIcon(QObject):
    def __init__(self, app: QApplication) -> None:
        super().__init__(app)
        self._app = app
        self._default = QIcon(str(package_resource_path("logo.png")))
        self._dark = QIcon(_DarkTaskbarIcon(self._default))
        # Xenix forces a light app palette, so colorSchemeChanged can stay silent.
        app.styleHints().installEventFilter(self)
        self._refresh()

    def _refresh(self) -> None:
        self._app.setWindowIcon(self._dark if _dark_taskbar() else self._default)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.ThemeChange:
            self._refresh()
        return False
