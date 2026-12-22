"""Delegate scheduling, download, verification and relaunch to Sparkle."""

from __future__ import annotations

import ctypes
import logging
from pathlib import Path
import plistlib
import sys

from PySide6.QtCore import QCoreApplication, QObject, Signal
from PySide6.QtWidgets import QWidget

from .dialogs import show_message


def bundled_updater() -> Path | None:
    if sys.platform != "darwin" or not getattr(sys, "frozen", False):
        return None
    contents = Path(sys.executable).parent.parent
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    if not info.get("SUFeedURL"):
        return None
    return contents / "Frameworks/libxenix-updates.dylib"


def load_updater(bridge: Path) -> ctypes.CDLL:
    library = ctypes.CDLL(str(bridge))
    library.xenix_update.argtypes = [ctypes.c_bool]
    library.xenix_update.restype = ctypes.c_bool
    return library


class MacUpdateController(QObject):
    operation_active_changed = Signal(bool)
    active = False  # Sparkle presents and manages its own progress UI.
    can_auto_check = True

    def __init__(self, owner: QWidget, bridge: Path) -> None:
        super().__init__(owner)
        self._owner = owner
        self._bridge = bridge
        self._library: ctypes.CDLL | None = None
        self._closing = False

    def start_background_check(self) -> None:
        self._start(interactive=False)

    def request_update(self) -> None:
        self._start(interactive=True)

    def _start(self, *, interactive: bool) -> None:
        if self._closing:
            return
        try:
            self._library = self._library or load_updater(self._bridge)
            if self._library.xenix_update(interactive):
                return
        except (OSError, AttributeError):
            logging.exception("Cannot load Sparkle")
        if interactive:
            show_message(
                "warning", self._owner,
                QCoreApplication.translate("SoftwareUpdateController", "Updates"),
                QCoreApplication.translate("SoftwareUpdateController", "Updates are unavailable in this build."),
            )

    def shutdown(self) -> None:
        self._closing = True

    def retranslate_ui(self) -> None:
        # Sparkle uses the app's macOS localization.
        pass
