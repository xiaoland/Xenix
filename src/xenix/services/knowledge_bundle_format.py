from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import zstandard

from ..exceptions import ValidationError
from .knowledge_canonical import MAX_CANONICAL_ASSETS_BYTES, CanonicalAsset

CANONICAL_SCHEMA_VERSION = 2
MAX_CANONICAL_JSON_BYTES = 256 * 1024 * 1024
MAX_CANONICAL_COMPRESSED_BYTES = 256 * 1024 * 1024
MAX_CANONICAL_MANIFEST_BYTES = 1024 * 1024
_MANIFEST_FILE = "manifest.json"
_ENVELOPE_FILE = "canonical-envelope.json.zst"
DOCUMENT_FILE = "docling-document.json.zst"
_MANIFEST_KEYS = frozenset(
    {
        "schema_version",
        "envelope_file",
        "envelope_sha256",
        "content_ir_file",
        "content_ir_sha256",
        "assets",
    }
)


BASE_FILES = frozenset({_MANIFEST_FILE, _ENVELOPE_FILE, DOCUMENT_FILE})


@dataclass(frozen=True)
class _CanonicalBundleMaterial:
    envelope_bytes: bytes
    document_bytes: bytes
    envelope_sha256: str
    content_ir_sha256: str
    assets: tuple[CanonicalAsset, ...]
    asset_descriptors: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class DecodedBundle:
    envelope: dict[str, Any]
    document: dict[str, Any]
    envelope_sha256: str
    content_ir_sha256: str
    assets: list[dict[str, Any]]


def decode(
    directory: Path,
    read: Callable[[Path, int], bytes],
    *,
    expected_envelope_sha256: str | None = None,
    expected_content_ir_sha256: str | None = None,
) -> DecodedBundle:
    """Validate the manifest, document binding and asset inventory under the caller's file policy."""
    manifest = _read_manifest(directory, read)
    if expected_envelope_sha256 and manifest["envelope_sha256"] != expected_envelope_sha256:
        raise ValueError("expected envelope hash")
    if expected_content_ir_sha256 and manifest["content_ir_sha256"] != expected_content_ir_sha256:
        raise ValueError("expected content hash")
    envelope = _read_json(directory / _ENVELOPE_FILE, read, manifest["envelope_sha256"])
    document = _read_json(directory / DOCUMENT_FILE, read, manifest["content_ir_sha256"])
    content_ir = envelope.get("content_ir")
    if not isinstance(content_ir, dict) or content_ir.get("kind") != "DoclingDocument":
        raise ValueError("content descriptor")
    if content_ir.get("relative_path") != DOCUMENT_FILE or content_ir.get("sha256") != manifest["content_ir_sha256"]:
        raise ValueError("bound content hash")
    assets = _validated_asset_descriptors(manifest["assets"])
    if envelope.get("assets") != assets:
        raise ValueError("asset manifest binding")
    return DecodedBundle(envelope, document, manifest["envelope_sha256"], manifest["content_ir_sha256"], assets)


def _read_manifest(directory: Path, read: Callable[[Path, int], bytes]) -> dict[str, Any]:
    manifest = json.loads(read(directory / _MANIFEST_FILE, MAX_CANONICAL_MANIFEST_BYTES).decode("utf-8"))
    if not isinstance(manifest, dict) or set(manifest) != _MANIFEST_KEYS:
        raise ValueError("manifest fields")
    if manifest["schema_version"] != CANONICAL_SCHEMA_VERSION:
        raise ValueError("manifest version")
    if manifest["envelope_file"] != _ENVELOPE_FILE or manifest["content_ir_file"] != DOCUMENT_FILE:
        raise ValueError("manifest file names")
    return manifest


def _read_json(path: Path, read: Callable[[Path, int], bytes], digest: str) -> dict[str, Any]:
    raw = _decompress_bounded(read(path, MAX_CANONICAL_COMPRESSED_BYTES))
    if _sha256_bytes(raw) != digest:
        raise ValueError("content hash")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("document JSON")
    return data


def prepare(
    *,
    envelope: dict[str, Any],
    docling_document: dict[str, Any],
    assets: Sequence[CanonicalAsset],
) -> _CanonicalBundleMaterial:
    verified_assets = tuple(_validated_assets(assets))
    asset_descriptors = tuple(asset.descriptor() for asset in verified_assets)
    document_bytes = _canonical_json_bytes(docling_document)
    content_ir_sha256 = _sha256_bytes(document_bytes)
    frozen_envelope = json.loads(json.dumps(envelope, ensure_ascii=False))
    frozen_envelope["schema_version"] = CANONICAL_SCHEMA_VERSION
    frozen_envelope["content_ir"] = {
        "kind": "DoclingDocument",
        "relative_path": DOCUMENT_FILE,
        "sha256": content_ir_sha256,
    }
    declared_assets = frozen_envelope.get("assets")
    if declared_assets not in (None, list(asset_descriptors)):
        raise ValidationError(
            "Knowledge canonical asset manifest does not match its payloads.",
            error_code="knowledge_canonical_asset_integrity_failed",
        )
    frozen_envelope["assets"] = list(asset_descriptors)
    envelope_bytes = _canonical_json_bytes(frozen_envelope)
    return _CanonicalBundleMaterial(
        envelope_bytes=envelope_bytes,
        document_bytes=document_bytes,
        envelope_sha256=_sha256_bytes(envelope_bytes),
        content_ir_sha256=content_ir_sha256,
        assets=verified_assets,
        asset_descriptors=asset_descriptors,
    )


def write_directory(
    directory: Path,
    material: _CanonicalBundleMaterial,
) -> None:
    directory.mkdir(parents=False, exist_ok=False)
    compressor = zstandard.ZstdCompressor(level=7, write_checksum=True)
    for asset in material.assets:
        asset_path = directory.joinpath(*Path(asset.relative_path).parts)
        asset_path.parent.mkdir(parents=True, exist_ok=True)
        _write_file_fsynced(asset_path, asset.payload)
    _write_file_fsynced(
        directory / _ENVELOPE_FILE,
        compressor.compress(material.envelope_bytes),
    )
    _write_file_fsynced(
        directory / DOCUMENT_FILE,
        compressor.compress(material.document_bytes),
    )
    _write_file_fsynced(
        directory / _MANIFEST_FILE,
        _canonical_json_bytes(
            {
                "schema_version": CANONICAL_SCHEMA_VERSION,
                "envelope_file": _ENVELOPE_FILE,
                "envelope_sha256": material.envelope_sha256,
                "content_ir_file": DOCUMENT_FILE,
                "content_ir_sha256": material.content_ir_sha256,
                "assets": list(material.asset_descriptors),
            }
        ),
    )


def _canonical_json_bytes(value: Any) -> bytes:
    try:
        payload = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValidationError("Knowledge canonical content is not valid JSON.") from exc
    if len(payload) > MAX_CANONICAL_JSON_BYTES:
        raise ValidationError("Knowledge canonical content exceeds the supported size.")
    return payload


def _decompress_bounded(payload: bytes) -> bytes:
    value = zstandard.ZstdDecompressor().decompress(
        payload,
        max_output_size=MAX_CANONICAL_JSON_BYTES,
    )
    if len(value) > MAX_CANONICAL_JSON_BYTES:
        raise ValueError("canonical payload too large")
    return value


def _validated_assets(assets: Sequence[CanonicalAsset]) -> tuple[CanonicalAsset, ...]:
    if isinstance(assets, (str, bytes, bytearray)):
        raise ValidationError("Knowledge canonical assets are invalid.")
    ordered = tuple(sorted(assets, key=lambda asset: asset.relative_path))
    try:
        descriptors = _validated_asset_descriptors([asset.descriptor() for asset in ordered])
    except ValueError as exc:
        raise ValidationError("Knowledge canonical assets are invalid.") from exc
    if descriptors != [asset.descriptor() for asset in ordered]:
        raise ValidationError("Knowledge canonical assets are invalid.")
    for asset in ordered:
        if (
            not isinstance(asset.payload, bytes)
            or len(asset.payload) != asset.size
            or _sha256_bytes(asset.payload) != asset.sha256
        ):
            raise ValidationError(
                "Knowledge canonical asset failed integrity validation.",
                error_code="knowledge_canonical_asset_integrity_failed",
            )
    return ordered


def _asset_descriptor(item: object) -> dict[str, Any]:
    if not isinstance(item, dict) or set(item) != {
        "relative_path",
        "media_type",
        "sha256",
        "size",
    }:
        raise ValueError("asset descriptor")
    relative_path = item.get("relative_path")
    media_type = item.get("media_type")
    digest = item.get("sha256")
    size = item.get("size")
    if (
        not isinstance(relative_path, str)
        or not isinstance(media_type, str)
        or not isinstance(digest, str)
        or type(size) is not int
        or size < 1
    ):
        raise ValueError("asset descriptor fields")
    if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest):
        raise ValueError("asset digest")
    relative = PurePosixPath(relative_path)
    if (
        relative.as_posix() != relative_path
        or relative.is_absolute()
        or len(relative.parts) != 2
        or relative.parts[0] != "assets"
        or not relative.parts[1].startswith(f"{digest}.")
        or relative.parts[1].split(".")[-1] not in {"jpg", "png"}
        or media_type not in {"image/jpeg", "image/png"}
    ):
        raise ValueError("asset descriptor identity")

    return item


def _validated_asset_descriptors(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise ValueError("asset descriptors")
    descriptors: list[dict[str, Any]] = []
    total_size = 0
    for item in value:
        descriptor = _asset_descriptor(item)
        if descriptors and descriptor["relative_path"] <= descriptors[-1]["relative_path"]:
            raise ValueError("asset descriptor order or identity")
        total_size += descriptor["size"]
        if total_size > MAX_CANONICAL_ASSETS_BYTES:
            raise ValueError("asset total size")
        descriptors.append(descriptor)
    return descriptors


def _write_file_fsynced(path: Path, payload: bytes) -> None:
    with path.open("xb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())


def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()
