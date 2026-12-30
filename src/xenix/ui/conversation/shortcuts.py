from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, cast

from PySide6.QtCore import QKeyCombination, Qt
from PySide6.QtGui import QKeySequence


SHORTCUT_SETTINGS_FILE = "shortcuts.json"
PORTABLE = QKeySequence.SequenceFormat.PortableText
# Portable "Meta" is the Control key on macOS, where Command+M minimizes the window.
_VOICE_MODIFIER = "Meta" if sys.platform == "darwin" else "Ctrl"
DEFAULT_VOICE_SHORTCUT = f"{_VOICE_MODIFIER}+M"
# Fallbacks keep the same modifier, so macOS never lands on Command+Option+M (minimize all).
_VOICE_FALLBACKS = (f"{_VOICE_MODIFIER}+Shift+M", f"{_VOICE_MODIFIER}+Alt+M")


def normalized_key(combination: QKeyCombination) -> QKeyCombination:
    key = combination.key()
    return QKeyCombination(
        combination.keyboardModifiers() & ~Qt.KeyboardModifier.KeypadModifier,
        Qt.Key.Key_Return if key == Qt.Key.Key_Enter else key,
    )


def shortcut_key(text: str) -> QKeyCombination:
    sequence = QKeySequence.fromString(text, PORTABLE)
    if sequence.count() != 1:
        raise ValueError("A shortcut must contain one key combination.")
    # PySide exposes sequence indexing at runtime, but omits it from its stub.
    combination = cast(Sequence[QKeyCombination], sequence)[0]
    if combination.key() == Qt.Key.Key_unknown:
        raise ValueError("A shortcut must contain one key combination.")
    return normalized_key(combination)


WorkingSend = Literal["queue", "steer"]


@dataclass(frozen=True)
class ConversationShortcuts:
    """How the composer sends: one button and key for the usual way, a second key for the other way.

    While Xenix is still answering, *working_send* decides whether Send queues the message for after the answer or
    steers the answer in progress; the *alternate* key does the other one. When Xenix is idle both keys simply send.
    """

    send: str = "Return"
    alternate: str = "Ctrl+Return"
    voice: str = DEFAULT_VOICE_SHORTCUT
    working_send: WorkingSend = "queue"

    def __post_init__(self) -> None:
        if len({shortcut_key(self.send), shortcut_key(self.alternate), shortcut_key(self.voice)}) != 3:
            raise ValueError("Conversation shortcuts must be distinct.")
        if self.working_send not in ("queue", "steer"):
            raise ValueError("Unknown way to send while Xenix is working.")

    @classmethod
    def load(cls, path: Path) -> ConversationShortcuts:
        if not path.is_file():
            return cls()
        try:
            payload = json.loads(path.read_bytes())
        except (OSError, ValueError):
            return cls()
        if not isinstance(payload, dict):
            return cls()
        # Earlier versions stored the second key as "steer", when it always steered.
        alternate = payload.get("alternate", payload.get("steer"))
        if not isinstance(payload.get("send"), str) or not isinstance(alternate, str):
            return cls()
        working_send = payload.get("working_send")
        if working_send not in ("queue", "steer"):
            working_send = "queue"
        voice = payload.get("voice")
        # Files from earlier versions have no voice key, and their other keys may already use its default.
        for candidate in (voice if isinstance(voice, str) else DEFAULT_VOICE_SHORTCUT, *_VOICE_FALLBACKS):
            try:
                return cls(send=payload["send"], alternate=alternate, voice=candidate, working_send=working_send)
            except ValueError:
                continue
        return cls()

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=path.parent) as directory:
            temporary = Path(directory) / path.name
            temporary.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
            temporary.replace(path)
