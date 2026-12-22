
from __future__ import annotations

import hashlib
import os
import shutil
import urllib.request
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlparse
from uuid import uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError as PydanticValidationError,
    field_validator,
    model_validator,
)




ROOT = Path(__file__).resolve().parents[1]
NATIVE_ROOT = ROOT / "native" / "knowledge_ocr"
LOCK_PATH = NATIVE_ROOT / "runtime.lock.json"

RUNTIME_MANIFEST_NAME = "runtime.json"
BINARY_SUFFIXES = frozenset({".dll", ".exe"})
REQUIRED_DOWNLOADS = {
    "paddle_inference",
    "opencv",
    "detection_model",
    "recognition_model",
    "abseil",
    "clipper",
    "nlohmann",
    "dirent",
    "golden_image",
}


def _content_addressed_artifact_name(runtime_id: str, artifact_sha256: str) -> str:
    return f"xenix-knowledge-ocr-win-x64-{runtime_id}-{artifact_sha256}.zip"


class _LockDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


def _validated_https_url(value: str) -> str:
    if value != value.strip():
        raise ValueError("URL must not contain surrounding whitespace.")
    parsed = urlparse(value)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError("URL must be absolute HTTPS.")
    return value


class PaddleOcrSourceLock(_LockDocument):
    repository: str
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")

    @field_validator("repository")
    @classmethod
    def _repository_must_be_https(cls, value: str) -> str:
        return _validated_https_url(value)


class DownloadLock(_LockDocument):
    url: str
    bytes: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("url")
    @classmethod
    def _url_must_be_https(cls, value: str) -> str:
        return _validated_https_url(value)


class ToolchainLock(_LockDocument):
    cmake_minimum: str = Field(min_length=1)
    generator: str = Field(min_length=1)
    architecture: str = Field(min_length=1)
    vcomp140_version: str = Field(min_length=1)
    vcomp140_bytes: int = Field(gt=0)
    vcomp140_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator(
        "cmake_minimum",
        "generator",
        "architecture",
        "vcomp140_version",
    )
    @classmethod
    def _values_must_be_trimmed(cls, value: str) -> str:
        if value != value.strip():
            raise ValueError("Toolchain values must not contain surrounding whitespace.")
        return value


class KnowledgeOcrRuntimeLock(_LockDocument):
    schema_version: Literal[1]
    protocol_version: Literal[2]
    runtime_id: str
    model_pack_id: str
    paddleocr: PaddleOcrSourceLock
    downloads: dict[str, DownloadLock]
    toolchain: ToolchainLock
    runtime_files: list[str]

    @field_validator("runtime_id", "model_pack_id")
    @classmethod
    def _identity_must_be_a_file_name(cls, value: str) -> str:
        if not value or value != value.strip() or Path(value).name != value:
            raise ValueError("Runtime identities must be non-empty file names.")
        return value

    @field_validator("downloads")
    @classmethod
    def _downloads_must_be_complete(
        cls,
        value: dict[str, DownloadLock],
    ) -> dict[str, DownloadLock]:
        if set(value) != REQUIRED_DOWNLOADS:
            raise ValueError("Required download closure is incomplete.")
        return value

    @model_validator(mode="after")
    def _runtime_files_must_be_complete(self) -> Self:
        if (
            not self.runtime_files
            or len(self.runtime_files) != len(set(self.runtime_files))
            or any(
                not name
                or name != name.strip()
                or name in {".", ".."}
                or Path(name).name != name
                for name in self.runtime_files
            )
        ):
            raise ValueError("Runtime files must be unique non-empty file names.")
        return self

def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_lock(path: Path = LOCK_PATH) -> KnowledgeOcrRuntimeLock:
    try:
        lock = KnowledgeOcrRuntimeLock.model_validate_json(
            path.read_text(encoding="utf-8")
        )
    except (OSError, PydanticValidationError) as exc:
        raise RuntimeError(f"Knowledge OCR runtime lock is invalid: {path}") from exc
    return lock


def download_locked(name: str, item: DownloadLock, cache: Path) -> Path:
    suffix = Path(urlparse(item.url).path).suffix or ".bin"
    target = cache / f"{name}{suffix}"
    cache.mkdir(parents=True, exist_ok=True)
    if _matches_lock(target, item):
        return target
    partial = target.with_name(f".{target.name}.{uuid4().hex}.part")
    try:
        with urllib.request.urlopen(item.url, timeout=120) as response, partial.open(
            "wb"
        ) as output:
            shutil.copyfileobj(response, output, length=1024 * 1024)
        if not _matches_lock(partial, item):
            raise RuntimeError(f"Downloaded Knowledge OCR input failed verification: {name}")
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)
    return target


def _matches_lock(path: Path, item: DownloadLock) -> bool:
    return (
        path.is_file()
        and path.stat().st_size == item.bytes
        and sha256_file(path) == item.sha256
    )
