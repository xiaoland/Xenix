
from __future__ import annotations

import json
import os
import shutil
import struct
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, Literal, Self, cast
from uuid import uuid4

from pydantic import Field, field_validator, model_validator

from .knowledge_ocr_inputs import KnowledgeOcrRuntimeLock, _LockDocument, sha256_file
from .knowledge_ocr_native import (
    NativeRuntimeBuild,
    find_runtime_file,
    safe_extract_zip,
    verify_vcomp,
)


MAX_PROTOCOL_MESSAGE_BYTES = 16 * 1024 * 1024
ARCHIVE_TIMESTAMP = (2026, 1, 1, 0, 0, 0)
RUNTIME_DIRECTORY = "xenix-knowledge-ocr"
PIPELINE_CONFIG_NAME = "OCR.yaml"
RUNTIME_MANIFEST_NAME = "runtime.json"
BINARY_SUFFIXES = frozenset({".dll", ".exe"})

def _content_addressed_artifact_name(runtime_id: str, artifact_sha256: str) -> str:
    return f"xenix-knowledge-ocr-win-x64-{runtime_id}-{artifact_sha256}.zip"

class KnowledgeOcrRuntimeCatalog(_LockDocument):
    schema_version: Literal[1]
    artifact_name: str
    artifact_bytes: int = Field(gt=0)
    artifact_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    protocol_version: Literal[2]
    runtime_id: str
    model_pack_id: str

    @field_validator("artifact_name")
    @classmethod
    def _artifact_name_must_be_safe(cls, value: str) -> str:
        if not value or value in {".", ".."} or Path(value).name != value:
            raise ValueError("Artifact name must be a safe file name.")
        return value

    @model_validator(mode="after")
    def _artifact_name_must_match_content_identity(self) -> Self:
        expected = _content_addressed_artifact_name(
            self.runtime_id,
            self.artifact_sha256,
        )
        if self.artifact_name != expected:
            raise ValueError(
                "Artifact name must include the runtime and content identities."
            )
        return self

def stage_runtime(
    lock: KnowledgeOcrRuntimeLock,
    build: NativeRuntimeBuild,
    notices: Path,
) -> Path:
    stage_parent = build.workspace / "stage"
    if stage_parent.exists():
        shutil.rmtree(stage_parent)
    runtime = stage_parent / RUNTIME_DIRECTORY
    runtime.mkdir(parents=True)
    build_root = build.workspace / "cmake"
    dependency_roots = [build_root, build.inputs.paddle_sdk, build.inputs.opencv_sdk]
    for name in lock.runtime_files:
        dependency_source: Path | None
        if name == "xenix-ocr.exe":
            dependency_source = build.worker
        elif name == "vcomp140.dll":
            verify_vcomp(build.vcomp, lock.toolchain)
            dependency_source = build.vcomp
        else:
            dependency_source = next(
                (find_runtime_file(root, name) for root in dependency_roots if list(root.rglob(name))),
                None,
            )
            if dependency_source is None:
                raise RuntimeError(f"Required native OCR dependency is missing: {name}")
        shutil.copy2(dependency_source, runtime / name)

    models = runtime / "models"
    shutil.copytree(build.inputs.detection_model, models / "PP-OCRv6_medium_det")
    shutil.copytree(build.inputs.recognition_model, models / "PP-OCRv6_medium_rec")
    shutil.copy2(notices, runtime)

    _stage_license_notices(runtime, build.source, build.inputs.opencv_sdk)

    files = [manifest_entry(path, runtime) for path in sorted(runtime.rglob("*")) if path.is_file()]
    manifest = {
        "schema_version": 1,
        "protocol_version": lock.protocol_version,
        "runtime_id": lock.runtime_id,
        "model_pack_id": lock.model_pack_id,
        "engine": "paddle-inference",
        "engine_version": "3.3.0",
        "architecture": "windows-x86_64",
        "executable": "xenix-ocr.exe",
        "models": {
            "detection": "models/PP-OCRv6_medium_det",
            "recognition": "models/PP-OCRv6_medium_rec",
        },
        "files": files,
    }
    (runtime / RUNTIME_MANIFEST_NAME).write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return runtime


def _stage_license_notices(runtime: Path, source: Path, opencv_sdk: Path) -> None:
    licenses = runtime / "licenses"
    licenses.mkdir()
    paddle_license = find_runtime_file(source, "LICENSE")
    shutil.copy2(paddle_license, licenses / "PaddleOCR-LICENSE.txt")
    shutil.copy2(paddle_license, licenses / "Paddle-Inference-LICENSE.txt")
    shutil.copy2(find_runtime_file(opencv_sdk, "LICENSE"), licenses / "OpenCV-LICENSE.txt")
    shutil.copy2(
        find_runtime_file(source / "deploy" / "cpp_infer" / "third_party" / "abseil-cpp", "LICENSE"),
        licenses / "Abseil-LICENSE.txt",
    )
    shutil.copy2(
        find_runtime_file(source / "deploy" / "cpp_infer" / "third_party" / "nlohmann", "LICENSE.MIT"),
        licenses / "nlohmann-json-LICENSE.txt",
    )

def manifest_entry(path: Path, root: Path) -> dict[str, object]:
    return {
        "path": path.relative_to(root).as_posix(),
        "bytes": path.stat().st_size,
        "sha256": sha256_file(path),
    }


def _write_frame(stream: BinaryIO, payload: dict[str, object]) -> None:
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    stream.write(struct.pack(">I", len(encoded)))
    stream.write(encoded)
    stream.flush()


def _read_exact(stream: BinaryIO, size: int) -> bytes:
    result = bytearray()
    while len(result) < size:
        chunk = stream.read(size - len(result))
        if not chunk:
            raise RuntimeError("Native OCR worker closed its protocol stream.")
        result.extend(chunk)
    return bytes(result)


def _read_frame(stream: BinaryIO) -> dict[str, Any]:
    size = struct.unpack(">I", _read_exact(stream, 4))[0]
    if size < 2 or size > MAX_PROTOCOL_MESSAGE_BYTES:
        raise RuntimeError("Native OCR protocol response is outside its bound.")
    value = json.loads(_read_exact(stream, size))
    if not isinstance(value, dict):
        raise RuntimeError("Native OCR protocol response is not an object.")
    return value


def _request(
    process: subprocess.Popen[bytes],
    request_id: str,
    operation: str,
    arguments: dict[str, object],
) -> Any:
    assert process.stdin is not None and process.stdout is not None
    _write_frame(
        cast(BinaryIO, process.stdin),
        {
            "protocol_version": 2,
            "request_id": request_id,
            "operation": operation,
            "arguments": arguments,
        },
    )
    response = _read_frame(cast(BinaryIO, process.stdout))
    if response.get("request_id") != request_id or response.get("ok") is not True:
        raise RuntimeError(f"Native OCR protocol request failed: {operation}")
    return response.get("result")


def verify_runtime(runtime: Path, golden_image: Path, *, cwd: Path) -> None:
    log = runtime / "build-verification.log"
    with log.open("wb") as stderr:
        process = subprocess.Popen(
            [str(runtime / "xenix-ocr.exe"), "--stdio"],
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
        )
        try:
            _verify_worker_requests(process, runtime, golden_image)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
    log.unlink(missing_ok=True)


def _verify_worker_requests(process: subprocess.Popen[bytes], runtime: Path, golden_image: Path) -> None:
    version = _request(process, "version", "version", {})
    if version.get("runtime_id") != "paddle-inference-3.3.0-paddleocr-3.7.0-win-x64":
        raise RuntimeError("Native OCR runtime identity is invalid.")
    initialized = _request(
        process,
        "initialize",
        "initialize",
        {
            "model_pack_id": "pp-ocrv6-medium-zh-en-1",
            "detection_model_path": str(runtime / "models" / "PP-OCRv6_medium_det"),
            "recognition_model_path": str(runtime / "models" / "PP-OCRv6_medium_rec"),
        },
    )
    if initialized != {"initialized": True}:
        raise RuntimeError("Native OCR initialization failed.")
    _request(process, "self-test", "self_test", {})
    for index in range(10):
        result = _request(
            process,
            f"recognize-{index}",
            "recognize",
            {"image_path": str(golden_image.resolve())},
        )
        text = "\n".join(str(region.get("text", "")) for region in result["regions"])
        if "登机牌" not in text or "BOARDING" not in text:
            raise RuntimeError("Native OCR golden result is incompatible.")
    _request(process, "shutdown", "shutdown", {})
    if process.wait(timeout=10) != 0:
        raise RuntimeError("Native OCR worker did not shut down cleanly.")


def write_content_addressed_archive(
    runtime: Path,
    output: Path,
    *,
    runtime_id: str,
) -> Path:
    output.mkdir(parents=True, exist_ok=True)
    temporary = output / f".knowledge-ocr-{uuid4().hex}.zip"
    try:
        _write_runtime_zip(runtime, temporary)
        artifact_sha256 = sha256_file(temporary)
        destination = output / _content_addressed_artifact_name(
            runtime_id,
            artifact_sha256,
        )
        if destination.exists():
            if sha256_file(destination) != artifact_sha256:
                raise RuntimeError(
                    "Knowledge OCR content-addressed artifact conflicts with existing output."
                )
        else:
            os.replace(temporary, destination)
        return destination
    finally:
        temporary.unlink(missing_ok=True)


def _write_runtime_zip(runtime: Path, destination: Path) -> None:
    with zipfile.ZipFile(
        destination,
        "x",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=9,
    ) as package:
        for path in sorted(runtime.rglob("*")):
            if not path.is_file():
                continue
            relative = Path(RUNTIME_DIRECTORY) / path.relative_to(runtime)
            info = zipfile.ZipInfo(relative.as_posix(), ARCHIVE_TIMESTAMP)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            package.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)


def _verify_archive_members(archive: Path) -> None:
    with zipfile.ZipFile(archive) as package:
        members = package.infolist()
        if not members:
            raise RuntimeError("Knowledge OCR archive is empty.")
        names: set[str] = set()
        prefix = f"{RUNTIME_DIRECTORY}/"
        for member in members:
            name = member.filename
            if (
                not name
                or name in names
                or name.endswith("/")
                or not name.startswith(prefix)
            ):
                raise RuntimeError("Knowledge OCR archive layout is invalid.")
            names.add(name)
            if PurePosixPath(name).name == PIPELINE_CONFIG_NAME:
                raise RuntimeError(
                    "Knowledge OCR archive must not contain a pipeline config."
                )


def _manifest_path(value: object) -> str:
    if not isinstance(value, str) or not value or "\\" in value:
        raise RuntimeError("Knowledge OCR runtime manifest has an invalid file path.")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise RuntimeError("Knowledge OCR runtime manifest has an invalid file path.")
    return path.as_posix()


def _verify_runtime_manifest(runtime: Path, lock: KnowledgeOcrRuntimeLock) -> None:
    manifest_path = runtime / RUNTIME_MANIFEST_NAME
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("Knowledge OCR runtime manifest is invalid.") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("Knowledge OCR runtime manifest is invalid.")
    if (
        payload.get("schema_version") != 1
        or payload.get("protocol_version") != 2
        or payload.get("protocol_version") != lock.protocol_version
        or payload.get("runtime_id") != lock.runtime_id
        or payload.get("model_pack_id") != lock.model_pack_id
    ):
        raise RuntimeError("Knowledge OCR runtime manifest identity is invalid.")
    files = payload.get("files")
    if not isinstance(files, list):
        raise RuntimeError("Knowledge OCR runtime manifest is invalid.")

    expected: set[str] = set()
    for entry in files:
        relative = _verify_manifest_entry(runtime, entry, expected)
        expected.add(relative)

    actual = {
        path.relative_to(runtime).as_posix()
        for path in runtime.rglob("*")
        if path.is_file() and path.name != RUNTIME_MANIFEST_NAME
    }
    if actual != expected:
        raise RuntimeError("Knowledge OCR archive contains unmanifested files.")
    if any(PurePosixPath(relative).name == PIPELINE_CONFIG_NAME for relative in actual):
        raise RuntimeError("Knowledge OCR archive must not contain a pipeline config.")


def _verify_manifest_entry(runtime: Path, entry: object, expected: set[str]) -> str:
    if not isinstance(entry, dict) or set(entry) != {"path", "bytes", "sha256"}:
        raise RuntimeError("Knowledge OCR runtime manifest is invalid.")
    relative = _manifest_path(entry["path"])
    if relative == RUNTIME_MANIFEST_NAME or relative in expected:
        raise RuntimeError("Knowledge OCR runtime manifest is invalid.")
    size = entry["bytes"]
    digest = entry["sha256"]
    if type(size) is not int or size < 0 or not isinstance(digest, str):
        raise RuntimeError("Knowledge OCR runtime manifest is invalid.")
    target = runtime.joinpath(*PurePosixPath(relative).parts)
    if (
        not target.is_file()
        or target.stat().st_size != size
        or sha256_file(target) != digest
    ):
        raise RuntimeError("Knowledge OCR runtime manifest file verification failed.")
    return relative


def _binary_contains(path: Path, pattern: bytes) -> bool:
    overlap = max(0, len(pattern) - 1)
    tail = b""
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            content = tail + chunk
            if pattern in content:
                return True
            tail = content[-overlap:] if overlap else b""
    return False


def _verify_runtime_binary_provenance(
    runtime: Path,
    forbidden_fragments: tuple[str, ...],
) -> None:
    patterns: set[bytes] = set()
    for fragment in forbidden_fragments:
        if not fragment:
            raise RuntimeError("Knowledge OCR binary provenance marker is invalid.")
        try:
            patterns.add(fragment.encode("ascii"))
        except UnicodeEncodeError:
            patterns.add(fragment.encode("utf-8"))
        patterns.add(fragment.encode("utf-16le"))
    binaries = sorted(
        path
        for path in runtime.rglob("*")
        if path.is_file() and path.suffix.lower() in BINARY_SUFFIXES
    )
    if not binaries:
        raise RuntimeError("Knowledge OCR runtime has no native binaries to verify.")
    for binary in binaries:
        if any(_binary_contains(binary, pattern) for pattern in patterns):
            raise RuntimeError(
                "Knowledge OCR runtime binary contains forbidden build provenance."
            )


@dataclass(frozen=True)
class BuildProvenance:
    source: Path
    nonce: str

    def forbidden_markers(self) -> tuple[str, ...]:
        resolved = self.source.resolve()
        return (self.nonce, str(resolved), resolved.as_posix())


def verify_consumer_archive(
    archive: Path,
    golden_image: Path,
    verification: Path,
    lock: KnowledgeOcrRuntimeLock,
    *,
    provenance: BuildProvenance | None = None,
) -> None:
    """Verify the release artifact from a source-free consumer topology."""

    if provenance is not None and provenance.source.exists():
        raise RuntimeError("Knowledge OCR builder source checkout is still available.")
    shutil.rmtree(verification, ignore_errors=True)
    try:
        consumer = verification / "consumer"
        foreign_cwd = verification / "foreign-cwd"
        _verify_archive_members(archive)
        safe_extract_zip(archive, consumer)
        runtime = consumer / RUNTIME_DIRECTORY
        if not runtime.is_dir():
            raise RuntimeError("Knowledge OCR archive layout is invalid.")
        _verify_runtime_manifest(runtime, lock)
        if provenance is not None:
            _verify_runtime_binary_provenance(runtime, provenance.forbidden_markers())
        foreign_cwd.mkdir(parents=True)
        (foreign_cwd / PIPELINE_CONFIG_NAME).write_text(
            "invalid_pipeline_config: true\n",
            encoding="utf-8",
            newline="\n",
        )
        verify_runtime(runtime, golden_image, cwd=foreign_cwd)
    finally:
        shutil.rmtree(verification, ignore_errors=True)


def write_catalog(
    lock: KnowledgeOcrRuntimeLock,
    archive: Path,
    destination: Path,
) -> None:
    payload = KnowledgeOcrRuntimeCatalog(
        schema_version=1,
        artifact_name=archive.name,
        artifact_bytes=archive.stat().st_size,
        artifact_sha256=sha256_file(archive),
        protocol_version=lock.protocol_version,
        runtime_id=lock.runtime_id,
        model_pack_id=lock.model_pack_id,
    )
    destination.write_text(
        json.dumps(payload.model_dump(mode="json"), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
