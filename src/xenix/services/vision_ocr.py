"""Apple Vision runs locally, inside a short-lived process per page."""

from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path

from ..exceptions import ValidationError
from .paddle_ocr.contracts import MAX_PROTOCOL_MESSAGE_BYTES


def _helper() -> Path:
    root = Path(getattr(sys, "_MEIPASS", Path(sys.prefix) / "share/xenix"))
    return root / "xenix-vision"


@dataclass(frozen=True)
class VisionRuntime:
    def to_payload(self) -> dict[str, object]:
        return {"engine": "apple-vision", "engine_version": platform.mac_ver()[0], "architecture": platform.machine()}


@dataclass(frozen=True)
class VisionSession:
    root: Path
    runtime_descriptor = VisionRuntime()

    def recognize(self, image_path: Path, *, output_path: Path) -> dict[str, object]:
        if not all(path.resolve().is_relative_to(self.root) for path in (image_path, output_path)):
            raise ValidationError("OCR input and output must be inside the import workspace.")
        with output_path.open("xb") as output:
            subprocess.run(
                [_helper(), image_path], check=True, timeout=120, stdout=output, stderr=subprocess.DEVNULL,
            )
            if output.tell() > MAX_PROTOCOL_MESSAGE_BYTES:
                raise ValidationError("Vision OCR result exceeds the supported size.")
        try:
            payload = json.loads(output_path.read_bytes())
        except ValueError as exc:
            raise ValidationError("Invalid Vision OCR result.") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("regions"), list):
            raise ValidationError("Invalid Vision OCR regions.")
        return payload


class VisionOcrService:
    def is_ready(self) -> bool:
        return sys.platform == "darwin" and os.access(_helper(), os.X_OK)

    def open_session(self, *, allowed_root: Path, log_path: Path) -> nullcontext[VisionSession]:
        return nullcontext(VisionSession(allowed_root.resolve()))
