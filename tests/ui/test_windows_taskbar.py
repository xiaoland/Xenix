from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtWidgets import QLabel, QWidget

from tests.ui.scenario_adapter import capture
from xenix.ui import windows_taskbar


def _mark(window: QWidget, size: int, scale: float) -> str:
    image = window.windowIcon().pixmap(QSize(size, size), scale).toImage()
    assert image.width() == size * scale
    assert image.pixelColor(0, 0).alpha() == 0
    colors = [
        image.pixelColor(x, y)
        for x in range(image.width())
        for y in range(image.height())
        if image.pixelColor(x, y).alpha() > 240
    ]
    assert any(color.red() > color.green() > color.blue() for color in colors)
    strokes = [color.lightness() for color in colors if color.saturation() < 64]
    return "light" if sum(strokes) / len(strokes) > 128 else "dark"


def _preview(window: QLabel, name: str, background: str, size: int = 64) -> None:
    window.setFixedSize(320, 104)
    window.setAlignment(Qt.AlignmentFlag.AlignCenter)
    window.setStyleSheet(f"background-color: {background}")
    window.setPixmap(window.windowIcon().pixmap(size, size))
    capture(window, name)


def test_open_window_follows_taskbar_theme_without_recoloring_caption(qapp, qtbot, monkeypatch):
    dark = False
    monkeypatch.setattr(windows_taskbar, "_dark_taskbar", lambda: dark)
    original = qapp.windowIcon()
    watcher = windows_taskbar.WindowsTaskbarIcon(qapp)
    window = QLabel()
    qtbot.addWidget(window)
    try:
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        window.show()
        assert _mark(window, 32, 1.0) == "dark"
        _preview(window, "taskbar-icon-light", "#f3f3f3")
        dark = True
        qapp.sendEvent(qapp.styleHints(), QEvent(QEvent.Type.ThemeChange))
        # A 200% caption and a 100% taskbar both request 32 physical pixels.
        assert _mark(window, 16, 1.0) == "dark"
        _preview(window, "window-caption", "#f3f3f3", size=16)
        assert _mark(window, 16, 2.0) == "dark"
        assert _mark(window, 32, 1.0) == "light"
        assert _mark(window, 32, 1.5) == "light"
        _preview(window, "taskbar-icon-dark", "#202020")
        dark = False
        qapp.sendEvent(qapp.styleHints(), QEvent(QEvent.Type.ThemeChange))
        assert _mark(window, 32, 1.0) == "dark"
    finally:
        qapp.styleHints().removeEventFilter(watcher)
        watcher.deleteLater()
        qapp.setWindowIcon(original)
