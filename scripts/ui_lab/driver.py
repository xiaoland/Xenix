from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path
import sys

from PySide6.QtCore import QEventLoop, QLocale, QTimer
from PySide6.QtGui import QFont, QFontDatabase, QFontInfo, QRawFont
from PySide6.QtWidgets import QApplication, QWidget
from shiboken6 import isValid

from xenix.ui.design import WINDOWS_CJK_FAMILY, WINDOWS_UI_FAMILY, configure_application_theme

from .contracts import ScenarioSpec


def configure_scenario_application(app: QApplication, scenario: ScenarioSpec) -> None:
    """Apply the render identity declared by a scenario before construction."""
    configure_application_theme(app)
    app.setStyle(scenario.style_name)
    _ensure_scenario_font(scenario.font_family)
    font = QFont(scenario.font_family, scenario.font_point_size)
    if sys.platform == "win32" and scenario.font_family == WINDOWS_UI_FAMILY:
        _ensure_scenario_font(WINDOWS_CJK_FAMILY)
        font.setFamilies([WINDOWS_UI_FAMILY, WINDOWS_CJK_FAMILY])
    app.setFont(font)
    resolved = QFontInfo(app.font())
    raw_font = QRawFont.fromFont(app.font())
    if resolved.family().casefold() != scenario.font_family.casefold() or not all(
        raw_font.supportsCharacter(ord(character)) for character in "AaZz0123"
    ):
        raise RuntimeError(
            f"Scenario font {scenario.font_family!r} resolved to {resolved.family()!r}; "
            "capture requires the declared text font, not a fallback."
        )
    QLocale.setDefault(QLocale(scenario.locale_name))


def _ensure_scenario_font(family: str) -> None:
    # Qt's Windows offscreen backend can start without system font discovery.
    # Register installed files in this process only; never download/install fonts.
    if (
        sys.platform == "win32"
        and family in {WINDOWS_UI_FAMILY, "Microsoft YaHei", WINDOWS_CJK_FAMILY}
        and family not in QFontDatabase.families()
    ):
        fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        faces = (
            ("segoeui.ttf", "segoeuib.ttf", "segoeuii.ttf", "segoeuiz.ttf")
            if family == WINDOWS_UI_FAMILY
            else ("msyh.ttc", "msyhbd.ttc", "msyhl.ttc")
        )
        for filename in faces:
            if QFontDatabase.addApplicationFont(str(fonts / filename)) < 0:
                raise RuntimeError(f"Cannot load required scenario font face: {filename}")


def settle_scenario(
    root: QWidget,
    readiness: Callable[[], bool],
    *,
    timeout_ms: int = 2_000,
) -> None:
    """Process Qt events until one scenario is visible and ready."""
    loop = QEventLoop()
    poll = QTimer()
    poll.setInterval(10)
    timed_out = False
    root_deleted = False

    def inspect() -> None:
        nonlocal root_deleted
        if not isValid(root):
            root_deleted = True
            loop.quit()
        elif root.isVisible() and readiness():
            loop.quit()

    def timeout() -> None:
        nonlocal timed_out
        timed_out = True
        loop.quit()

    poll.timeout.connect(inspect)
    QTimer.singleShot(timeout_ms, timeout)
    poll.start()
    inspect()
    loop.exec()
    poll.stop()
    if root_deleted:
        raise RuntimeError("UI scenario root was deleted before it became ready")
    if timed_out:
        raise TimeoutError("UI scenario did not become ready before timeout")
