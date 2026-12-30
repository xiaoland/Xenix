"""Identify the reviewed model input separately from the Qt build that plays it."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

DIRECTORY = Path("scripts/ui_lab/sessions")
INPUT = DIRECTORY / "value-input.json"
RECORDING = DIRECTORY / "value-stream.json"
CASE = json.loads(INPUT.read_text(encoding="utf-8"))
ATTACHMENT = DIRECTORY / CASE["attachment"]
CHAT = json.loads(Path("infra/consumer/gateway.json").read_text(encoding="utf-8"))["chat"]
MODEL = CHAT["model"]


def generation_key() -> str:
    # Git blob IDs avoid differences in line endings between Windows and Linux checkouts.
    tree = subprocess.check_output(
        [
            "git",
            "ls-tree",
            "-r",
            "HEAD",
            "--",
            "src/xenix/services/agent",
            "src/xenix/services/llm",
            "src/xenix/services/storage/row_defaults.py",
            "src/xenix/services/answer_ui.py",
            "scripts/ui_lab/generate_stream.py",
        ]
    )
    return hashlib.sha256(tree + MODEL.encode() + INPUT.read_bytes() + ATTACHMENT.read_bytes()).hexdigest()


def current() -> bool:
    return RECORDING.exists() and json.loads(RECORDING.read_text(encoding="utf-8"))["generationKey"] == generation_key()


if __name__ == "__main__":
    print("mode=replay" if current() else "mode=generate")
