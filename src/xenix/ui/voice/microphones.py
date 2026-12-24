"""The microphone the user picked on this computer, and the ones connected now."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject

if TYPE_CHECKING:
    from PySide6.QtMultimedia import QAudioDevice

MICROPHONE_FILE = "voice_microphone.json"


@dataclass(frozen=True)
class Microphone:
    """An empty id follows the system default."""

    id: str = ""
    name: str = ""

    @classmethod
    def load(cls, path: Path) -> Microphone:
        try:
            payload = json.loads(path.read_bytes())
        except (OSError, ValueError):
            return cls()
        if not isinstance(payload, dict):
            return cls()
        identity, name = payload.get("id"), payload.get("name")
        return cls(identity, name) if isinstance(identity, str) and isinstance(name, str) else cls()

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=path.parent) as directory:
            temporary = Path(directory) / path.name
            temporary.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(path)


def _described(device: QAudioDevice) -> Microphone:
    return Microphone(bytes(device.id().data()).decode("utf-8", "replace"), device.description())


def connected_microphones() -> tuple[Microphone, list[Microphone]]:
    """The system default, then every connected microphone."""
    from PySide6.QtMultimedia import QMediaDevices

    default = QMediaDevices.defaultAudioInput()
    return (
        Microphone() if default.isNull() else _described(default),
        [_described(device) for device in QMediaDevices.audioInputs()],
    )


def watch_microphones(parent: QObject, changed: Callable[[], None]) -> None:
    """Report microphones being plugged in or removed for as long as the parent lives."""
    from PySide6.QtMultimedia import QMediaDevices

    QMediaDevices(parent).audioInputsChanged.connect(changed)


def input_device(chosen: Microphone) -> QAudioDevice:
    """The chosen microphone while it is connected, otherwise the system default."""
    from PySide6.QtMultimedia import QMediaDevices

    if chosen.id:
        for device in QMediaDevices.audioInputs():
            if _described(device).id == chosen.id:
                return device
    return QMediaDevices.defaultAudioInput()
