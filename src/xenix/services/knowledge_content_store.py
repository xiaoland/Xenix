from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

import zstandard

from ..config import AppPaths
from ..exceptions import ValidationError
from . import knowledge_bundle_format as bundle_format
from .knowledge_bundle_format import (
    CANONICAL_SCHEMA_VERSION as CANONICAL_SCHEMA_VERSION,
)
from .knowledge_canonical import CanonicalAsset
from .storage.layout import (
    knowledge_objects_root,
    knowledge_root,
    knowledge_staging_root,
)


@dataclass(frozen=True)
class StoredKnowledgeSource:
    sha256: str
    path: Path
    size: int


@dataclass(frozen=True)
class StoredCanonicalBundle:
    envelope_sha256: str
    content_ir_sha256: str
    relative_path: str
    path: Path


@dataclass(frozen=True)
class CanonicalBundle:
    envelope: dict[str, Any]
    docling_document: dict[str, Any]
    stored: StoredCanonicalBundle


@dataclass(frozen=True)
class CanonicalBundleIdentity:
    document_id: int
    import_id: int | None
    canonical_generation_id: int
    source_artifact_id: int | None
    library_id: str
    source_sha256: str
    source_format: str


class KnowledgeContentStore:
    """Own immutable source snapshots and verified canonical bundles.

    SQLite stores only contained paths relative to the Knowledge root.  A bundle is
    addressed by the deterministic envelope bytes; the envelope in turn binds the
    exact DoclingDocument JSON hash.  Existing targets are always reopened and
    verified instead of being trusted merely because a path exists.
    """

    def __init__(self, paths: AppPaths) -> None:
        self._root = knowledge_root(paths).resolve()
        self._objects = knowledge_objects_root(paths).resolve()
        self._staging = knowledge_staging_root(paths).resolve()
        self._objects.mkdir(parents=True, exist_ok=True)
        self._staging.mkdir(parents=True, exist_ok=True)

    def snapshot_source(
        self,
        source_path: Path,
        *,
        maximum_bytes: int | None = None,
    ) -> StoredKnowledgeSource:
        if maximum_bytes is not None and maximum_bytes < 1:
            raise ValueError("Knowledge source byte limit must be positive.")
        source = source_path.expanduser().resolve()
        if not source.is_file():
            raise ValidationError("Knowledge source must be an existing local file.")
        staged = self._staging / f"source-{uuid4().hex}.tmp"
        digest_builder = hashlib.sha256()
        size = 0
        try:
            with source.open("rb") as source_stream, staged.open("xb") as target_stream:
                for block in iter(lambda: source_stream.read(1024 * 1024), b""):
                    size += len(block)
                    if maximum_bytes is not None and size > maximum_bytes:
                        raise ValidationError(
                            "Knowledge source size is outside the supported range.",
                            error_code="knowledge_source_size_unsupported",
                        )
                    digest_builder.update(block)
                    target_stream.write(block)
                target_stream.flush()
                os.fsync(target_stream.fileno())
            digest = digest_builder.hexdigest()
            suffix = _safe_source_suffix(source.suffix)
            target = self._source_directory(digest) / f"source{suffix}"
            if target.exists():
                self._verify_source(target, expected_sha256=digest, expected_size=size)
                staged.unlink(missing_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                self._atomic_publish_file(staged, target)
                self._verify_source(target, expected_sha256=digest, expected_size=size)
            return StoredKnowledgeSource(sha256=digest, path=target, size=size)
        finally:
            staged.unlink(missing_ok=True)

    def verify_source_snapshot(
        self,
        source_path: Path,
        *,
        expected_sha256: str,
    ) -> StoredKnowledgeSource:
        """Re-establish CAS location and byte identity before every parse/resume."""

        _require_sha256(expected_sha256)
        candidate = source_path.expanduser()
        expected_directory = self._source_directory(expected_sha256)
        try:
            if candidate.name != "source" and not candidate.name.startswith("source."):
                raise ValueError("source name")
            if candidate.parent.resolve() != expected_directory.resolve():
                raise ValueError("source directory")
            self._reject_link_like_path(candidate, stop=self._root)
            resolved = candidate.resolve(strict=True)
            if resolved.parent != expected_directory.resolve(strict=True):
                raise ValueError("resolved source directory")
            size = resolved.stat().st_size
            self._verify_source(
                resolved,
                expected_sha256=expected_sha256,
                expected_size=size,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            raise ValidationError(
                "Knowledge source snapshot failed integrity validation.",
                error_code="knowledge_source_integrity_failed",
            ) from exc
        return StoredKnowledgeSource(
            sha256=expected_sha256,
            path=resolved,
            size=size,
        )

    def write_canonical_bundle(
        self,
        *,
        envelope: dict[str, Any],
        docling_document: dict[str, Any],
        assets: Sequence[CanonicalAsset] = (),
    ) -> StoredCanonicalBundle:
        material = bundle_format.prepare(
            envelope=envelope,
            docling_document=docling_document,
            assets=assets,
        )
        target = self._canonical_directory(material.envelope_sha256)
        relative_path = target.relative_to(self._root).as_posix()
        stored = StoredCanonicalBundle(
            envelope_sha256=material.envelope_sha256,
            content_ir_sha256=material.content_ir_sha256,
            relative_path=relative_path,
            path=target,
        )
        if target.exists():
            self.read_canonical_bundle(
                relative_path,
                expected_envelope_sha256=material.envelope_sha256,
                expected_content_ir_sha256=material.content_ir_sha256,
            )
            return stored

        staged = self._staging / f"canonical-{uuid4().hex}"
        try:
            bundle_format.write_directory(staged, material)
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.replace(staged, target)
            except OSError:
                if not target.exists():
                    raise
            self.read_canonical_bundle(
                relative_path,
                expected_envelope_sha256=material.envelope_sha256,
                expected_content_ir_sha256=material.content_ir_sha256,
            )
            return stored
        finally:
            if staged.exists():
                shutil.rmtree(staged, ignore_errors=True)

    def stage_canonical_bundle(
        self,
        stage: Path,
        *,
        envelope: dict[str, Any],
        docling_document: dict[str, Any],
        assets: Sequence[CanonicalAsset] = (),
    ) -> StoredCanonicalBundle:
        """Write a worker result only inside its private task directory."""

        relative_path = self._task_canonical_relative_path(stage)
        if stage.exists():
            raise ValidationError("Knowledge task output already exists.")
        material = bundle_format.prepare(
            envelope=envelope,
            docling_document=docling_document,
            assets=assets,
        )
        try:
            bundle_format.write_directory(stage, material)
            bundle = self.read_canonical_bundle(
                relative_path,
                expected_envelope_sha256=material.envelope_sha256,
                expected_content_ir_sha256=material.content_ir_sha256,
            )
            return bundle.stored
        except Exception:
            if stage.exists():
                shutil.rmtree(stage, ignore_errors=True)
            raise

    def publish_staged_canonical_bundle(
        self,
        relative_path: str,
        *,
        import_id: int,
        expected_envelope_sha256: str,
        expected_content_ir_sha256: str,
        expected_identity: CanonicalBundleIdentity,
    ) -> CanonicalBundle:
        """Admit one validated worker output into immutable CAS.

        Only the parent write coordinator calls this method. The child process can
        create a private task directory but cannot choose or mutate the published
        CAS location.
        """

        expected_relative = f"tasks/imports/{import_id}/canonical"
        if relative_path != expected_relative:
            raise ValidationError(
                "Knowledge worker output is outside its private task directory.",
                error_code="knowledge_canonical_integrity_failed",
            )
        staged = self._contained_path(relative_path)
        self._task_canonical_relative_path(staged)
        self.read_canonical_bundle(
            relative_path,
            expected_envelope_sha256=expected_envelope_sha256,
            expected_content_ir_sha256=expected_content_ir_sha256,
            expected_identity=expected_identity,
        )
        target = self._canonical_directory(expected_envelope_sha256)
        target_relative = target.relative_to(self._root).as_posix()
        if target.exists():
            bundle = self.read_canonical_bundle(
                target_relative,
                expected_envelope_sha256=expected_envelope_sha256,
                expected_content_ir_sha256=expected_content_ir_sha256,
                expected_identity=expected_identity,
            )
            shutil.rmtree(staged, ignore_errors=True)
            return bundle
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(staged, target)
        except OSError:
            if not target.exists():
                raise
            shutil.rmtree(staged, ignore_errors=True)
        return self.read_canonical_bundle(
            target_relative,
            expected_envelope_sha256=expected_envelope_sha256,
            expected_content_ir_sha256=expected_content_ir_sha256,
            expected_identity=expected_identity,
        )

    def discard_staged_canonical_bundle(self, import_id: int) -> None:
        if type(import_id) is not int or import_id < 1:
            return
        staged = self._root / "tasks" / "imports" / str(import_id) / "canonical"
        self._task_canonical_relative_path(staged)
        shutil.rmtree(staged, ignore_errors=True)

    def read_canonical_bundle(
        self,
        relative_path: str,
        *,
        expected_envelope_sha256: str | None = None,
        expected_content_ir_sha256: str | None = None,
        expected_identity: CanonicalBundleIdentity | None = None,
    ) -> CanonicalBundle:
        directory = self._contained_path(relative_path)
        if not directory.is_dir():
            raise ValidationError(
                "Knowledge canonical content is unavailable.",
                error_code="knowledge_canonical_unavailable",
            )
        try:
            decoded = bundle_format.decode(
                directory,
                _read_bounded,
                expected_envelope_sha256=expected_envelope_sha256,
                expected_content_ir_sha256=expected_content_ir_sha256,
            )
            if expected_identity is not None:
                _verify_envelope_identity(decoded.envelope, expected_identity)
            _verify_stored_assets(directory, decoded.assets)
        except (OSError, ValueError, json.JSONDecodeError, zstandard.ZstdError) as exc:
            raise ValidationError(
                "Knowledge canonical content failed integrity validation.",
                error_code="knowledge_canonical_integrity_failed",
            ) from exc
        return CanonicalBundle(
            envelope=decoded.envelope,
            docling_document=decoded.document,
            stored=StoredCanonicalBundle(
                envelope_sha256=decoded.envelope_sha256,
                content_ir_sha256=decoded.content_ir_sha256,
                relative_path=relative_path,
                path=directory,
            ),
        )

    def resolve_relative_path(self, relative_path: str) -> Path:
        return self._contained_path(relative_path)

    def resolve_legacy_canonical_path(self, stored_path: str) -> Path:
        """Resolve the v16-v18 single-file canonical locator without widening trust."""

        candidate = Path(stored_path).expanduser()
        if not candidate.is_absolute():
            candidate = self._root / candidate
        try:
            self._reject_link_like_path(candidate, stop=self._root)
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(self._root)
            if resolved.name != bundle_format.DOCUMENT_FILE or not resolved.is_file() or _path_is_link_like(resolved):
                raise ValueError("legacy canonical locator")
        except (OSError, RuntimeError, ValueError) as exc:
            raise ValidationError(
                "Legacy Knowledge canonical content is unavailable.",
                error_code="knowledge_canonical_unavailable",
            ) from exc
        return resolved

    def _source_directory(self, digest: str) -> Path:
        _require_sha256(digest)
        return self._objects / "source" / digest[:2] / digest[2:4] / digest

    def _canonical_directory(self, digest: str) -> Path:
        _require_sha256(digest)
        return self._objects / "canonical" / digest[:2] / digest[2:4] / digest

    def _contained_path(self, relative_path: str) -> Path:
        candidate = Path(relative_path)
        if candidate.is_absolute() or not relative_path.strip():
            raise ValidationError("Knowledge content path is invalid.")
        resolved = (self._root / candidate).resolve()
        try:
            resolved.relative_to(self._root)
        except ValueError as exc:
            raise ValidationError("Knowledge content path is invalid.") from exc
        return resolved

    def _task_canonical_relative_path(self, stage: Path) -> str:
        resolved = stage.resolve()
        try:
            relative = resolved.relative_to(self._root)
        except ValueError as exc:
            raise ValidationError("Knowledge task output path is invalid.") from exc
        parts = relative.parts
        if (
            len(parts) != 4
            or parts[:2] != ("tasks", "imports")
            or not parts[2].isascii()
            or not parts[2].isdecimal()
            or parts[2].startswith("0")
            or parts[3] != "canonical"
        ):
            raise ValidationError("Knowledge task output path is invalid.")
        return relative.as_posix()

    @staticmethod
    def _reject_link_like_path(path: Path, *, stop: Path) -> None:
        current = path
        while True:
            is_junction = getattr(current, "is_junction", None)
            if current.is_symlink() or bool(is_junction and is_junction()):
                raise ValueError("link-like Knowledge path")
            if current == stop:
                return
            if current.parent == current:
                raise ValueError("Knowledge root is not an ancestor")
            current = current.parent

    @staticmethod
    def _verify_source(path: Path, *, expected_sha256: str, expected_size: int) -> None:
        if path.stat().st_size != expected_size or bundle_format.sha256_file(path) != expected_sha256:
            raise ValidationError(
                "Knowledge source snapshot failed integrity validation.",
                error_code="knowledge_source_integrity_failed",
            )

    @staticmethod
    def _atomic_publish_file(staged: Path, target: Path) -> None:
        try:
            os.replace(staged, target)
        finally:
            staged.unlink(missing_ok=True)


def _read_bounded(path: Path, maximum_bytes: int) -> bytes:
    if _path_is_link_like(path):
        raise ValueError("link-like canonical file")
    size = path.stat().st_size
    if size < 1 or size > maximum_bytes:
        raise ValueError("canonical file size")
    with path.open("rb") as stream:
        payload = stream.read(size + 1)
    if len(payload) != size:
        raise ValueError("canonical file size")
    return payload


def _verify_stored_assets(directory: Path, assets: list[dict[str, Any]]) -> None:
    assets_root = directory / "assets"
    expected_paths: set[Path] = set()
    for descriptor in assets:
        relative = PurePosixPath(str(descriptor["relative_path"]))
        path = directory.joinpath(*relative.parts)
        if _path_is_link_like(path) or path.resolve().parent != assets_root.resolve():
            raise ValueError("asset containment")
        if path.stat().st_size != descriptor["size"]:
            raise ValueError("asset size")
        if bundle_format.sha256_file(path) != descriptor["sha256"]:
            raise ValueError("asset hash")
        expected_paths.add(path.resolve())
    if not assets_root.exists():
        if assets:
            raise ValueError("asset directory")
        return
    if _path_is_link_like(assets_root) or not assets_root.is_dir():
        raise ValueError("asset directory")
    actual_paths: set[Path] = set()
    for child in assets_root.rglob("*"):
        if _path_is_link_like(child):
            raise ValueError("asset link")
        if child.is_file():
            actual_paths.add(child.resolve())
        elif not child.is_dir():
            raise ValueError("asset entry")
    if actual_paths != expected_paths:
        raise ValueError("asset file set")


def _verify_envelope_identity(
    envelope: Any,
    expected: CanonicalBundleIdentity,
) -> None:
    if not isinstance(envelope, dict):
        raise ValueError("envelope identity")
    document = envelope.get("document")
    import_descriptor = envelope.get("import")
    source = envelope.get("source")
    if (
        envelope.get("canonical_generation_id") != expected.canonical_generation_id
        or not isinstance(document, dict)
        or document.get("id") != expected.document_id
        or document.get("library_id") != expected.library_id
        or not isinstance(import_descriptor, dict)
        or import_descriptor.get("id") != expected.import_id
        or not isinstance(source, dict)
        or source.get("artifact_id") != expected.source_artifact_id
        or source.get("sha256") != expected.source_sha256
        or source.get("format") != expected.source_format
    ):
        raise ValueError("envelope identity")


def _path_is_link_like(path: Path) -> bool:
    is_junction = getattr(path, "is_junction", None)
    return path.is_symlink() or bool(is_junction and is_junction())


def _safe_source_suffix(suffix: str) -> str:
    normalized = suffix.casefold()
    if normalized == ".jpeg":
        return ".jpg"
    if not normalized or len(normalized) > 12 or not normalized.startswith("."):
        return ".bin"
    if not normalized[1:].isalnum():
        return ".bin"
    return normalized


def _require_sha256(value: str) -> None:
    if len(value) != 64 or any(character not in "0123456789abcdef" for character in value):
        raise ValidationError("Knowledge content digest is invalid.")
