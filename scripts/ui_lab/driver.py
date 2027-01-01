from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path
import sys
from time import monotonic

from PySide6.QtCore import QAbstractAnimation, QEventLoop, QLocale, QTimer
from PySide6.QtGui import QFont, QFontDatabase, QFontInfo, QRawFont
from PySide6.QtWidgets import QApplication, QWidget
from shiboken6 import isValid

from xenix.ui.design import WINDOWS_CJK_FAMILY, WINDOWS_UI_FAMILY, configure_application_theme

from .contracts import ScenarioHandle, ScenarioSpec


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
            ("segoeui.ttf", "seguisb.ttf", "segoeuib.ttf", "segoeuii.ttf", "segoeuiz.ttf")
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
    """Wait for live content and finite transitions, leaving looping activity indicators running."""
    loop = QEventLoop()
    deadline = monotonic() + timeout_ms / 1_000
    while monotonic() < deadline:
        # Only wake the loop from Qt. Run probes on the caller's stack so errors reach the host.
        QTimer.singleShot(10, loop.quit)
        loop.exec()
        if not isValid(root):
            raise RuntimeError("UI scenario root was deleted before it became ready")
        if not root.isVisible() or not readiness():
            continue
        # An asynchronous status update can mark a scenario ready before its layout runs.
        layout = root.layout()
        if layout is not None and layout.activate():
            continue
        if monotonic() < deadline and not any(
            animation.state() == QAbstractAnimation.State.Running and animation.totalDuration() >= 0
            for animation in root.findChildren(QAbstractAnimation)
        ):
            return
    raise TimeoutError("UI scenario did not become ready before timeout")


def dispose_scenario(handle: ScenarioHandle) -> None:
    """Release a host-owned scenario even if its window disappeared during capture."""
    handle.close()
    if isValid(handle.root):
        handle.root.deleteLater()
