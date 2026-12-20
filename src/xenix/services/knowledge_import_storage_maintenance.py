from __future__ import annotations

import gc
import json
import os
import re
import shutil
import stat
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

import zstandard

from . import knowledge_bundle_format as bundle_format

_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_SHARD_PATTERN = re.compile(r"^[0-9a-f]{2}$")
_SOURCE_STAGE_PATTERN = re.compile(r"^source-([0-9a-f]{32})\.tmp$")
_CANONICAL_STAGE_PATTERN = re.compile(r"^canonical-([0-9a-f]{32})$")
_CANONICAL_ASSET_PATTERN = re.compile(r"^[0-9a-f]{64}\.(?:jpg|png)$")
_TRASH_TOKEN_PATTERN = re.compile(
    r"^(source-cas|canonical-cas)-([0-9a-f]{64})-([0-9a-f]{32})$"
    r"|^(source-stage|canonical-stage)-([0-9a-f]{32})-([0-9a-f]{32})$"
)
_TRASH_DIRECTORY_NAME = ".import-trash"
_WINDOWS_REPARSE_POINT = 0x0400
_WINDOWS_SHARING_VIOLATIONS = frozenset({5, 32, 33})
_SHARING_RETRY_DELAYS = (0.02, 0.08)


class KnowledgeImportStorageMaintenanceError(RuntimeError):
    """Raised when cleanup cannot establish a safe ownership boundary."""


@dataclass(frozen=True)
class KnowledgeImportStorageCleanupResult:
    source_cas_quarantined: int = 0
    canonical_bundles_quarantined: int = 0
    source_staging_quarantined: int = 0
    canonical_staging_quarantined: int = 0
    trash_deleted: int = 0
    trash_remaining: int = 0


class KnowledgeImportStorageMaintenance:
    """Reclaim definite crash orphans from one Knowledge content root.

    The caller supplies the live SQLite references and must run this startup-only
    operation before an import worker can publish into the same root.  Recognition
    is deliberately closed: unfamiliar layouts, unsafe references, and link-like
    entries are retained instead of being guessed into this cleanup authority.
    """

    def __init__(self, root: str | os.PathLike[str]) -> None:
        self._root = _absolute_path(root)
        self._objects_root = self._root / "objects"
        self._source_root = self._objects_root / "source"
        self._canonical_root = self._objects_root / "canonical"
        self._staging_root = self._root / "staging"
        self._trash_root = self._root / _TRASH_DIRECTORY_NAME

    def cleanup(
        self,
        *,
        referenced_source_paths: Iterable[str | os.PathLike[str]],
        referenced_canonical_paths: Iterable[str | os.PathLike[str]],
    ) -> KnowledgeImportStorageCleanupResult:
        """Atomically detach definite orphans, then best-effort delete private trash."""

        self._validate_root_topology()
        source_references = self._validated_source_references(referenced_source_paths)
        canonical_references = self._validated_canonical_references(referenced_canonical_paths)
        self._validate_trash_topology()

        if not self._root.exists():
            return KnowledgeImportStorageCleanupResult()

        trash_deleted = self._delete_recognized_trash()
        source_cas_quarantined = 0
        canonical_bundles_quarantined = 0

        for digest, path in self._iter_cas_directories(self._source_root):
            if path in source_references or not _is_recognized_source_cas(path, digest):
                continue
            if self._quarantine(path, kind="source-cas", identity=digest):
                source_cas_quarantined += 1

        for digest, path in self._iter_cas_directories(self._canonical_root):
            if path in canonical_references or not _is_recognized_canonical_bundle(path, digest):
                continue
            if self._quarantine(path, kind="canonical-cas", identity=digest):
                canonical_bundles_quarantined += 1

        source_staging_quarantined, canonical_staging_quarantined = self._quarantine_staging()

        trash_deleted += self._delete_recognized_trash()
        return KnowledgeImportStorageCleanupResult(
            source_cas_quarantined=source_cas_quarantined,
            canonical_bundles_quarantined=canonical_bundles_quarantined,
            source_staging_quarantined=source_staging_quarantined,
            canonical_staging_quarantined=canonical_staging_quarantined,
            trash_deleted=trash_deleted,
            trash_remaining=len(self._recognized_trash_entries()),
        )

    def _quarantine_staging(
        self,
    ) -> tuple[int, int]:
        source_staging_quarantined = 0
        canonical_staging_quarantined = 0
        for path in _safe_children(self._staging_root) or ():
            source_match = _SOURCE_STAGE_PATTERN.fullmatch(path.name)
            if source_match and _is_safe_regular_file(path):
                if self._quarantine(
                    path,
                    kind="source-stage",
                    identity=source_match.group(1),
                ):
                    source_staging_quarantined += 1
                continue

            canonical_match = _CANONICAL_STAGE_PATTERN.fullmatch(path.name)
            if canonical_match and _is_recognized_canonical_staging(path):
                if self._quarantine(
                    path,
                    kind="canonical-stage",
                    identity=canonical_match.group(1),
                ):
                    canonical_staging_quarantined += 1
        return source_staging_quarantined, canonical_staging_quarantined

    def _validated_source_references(
        self,
        values: Iterable[str | os.PathLike[str]],
    ) -> set[Path]:
        references: set[Path] = set()
        for value in _materialize_references(values):
            relative, absolute = self._contained_reference(value)
            parts = relative.parts
            if len(parts) != 6 or parts[:2] != ("objects", "source"):
                raise KnowledgeImportStorageMaintenanceError("Knowledge source reference has an unknown shape.")
            digest = parts[4]
            if (
                not _SHARD_PATTERN.fullmatch(parts[2])
                or not _SHARD_PATTERN.fullmatch(parts[3])
                or not _SHA256_PATTERN.fullmatch(digest)
                or parts[2] != digest[:2]
                or parts[3] != digest[2:4]
                or not _is_source_file_name(parts[5])
            ):
                raise KnowledgeImportStorageMaintenanceError("Knowledge source reference has an unknown shape.")
            references.add(absolute.parent)
        return references

    def _validated_canonical_references(
        self,
        values: Iterable[str | os.PathLike[str]],
    ) -> set[Path]:
        references: set[Path] = set()
        for value in _materialize_references(values):
            relative, absolute = self._contained_reference(value)
            parts = relative.parts
            if len(parts) != 5 or parts[:2] != ("objects", "canonical"):
                raise KnowledgeImportStorageMaintenanceError("Knowledge canonical reference has an unknown shape.")
            digest = parts[4]
            if (
                not _SHARD_PATTERN.fullmatch(parts[2])
                or not _SHARD_PATTERN.fullmatch(parts[3])
                or not _SHA256_PATTERN.fullmatch(digest)
                or parts[2] != digest[:2]
                or parts[3] != digest[2:4]
            ):
                raise KnowledgeImportStorageMaintenanceError("Knowledge canonical reference has an unknown shape.")
            references.add(absolute)
        return references

    def _contained_reference(
        self,
        value: str | os.PathLike[str],
    ) -> tuple[Path, Path]:
        try:
            raw = os.fspath(value)
        except TypeError as exc:
            raise KnowledgeImportStorageMaintenanceError("Knowledge storage reference must be path-like.") from exc
        if not isinstance(raw, str) or not raw.strip():
            raise KnowledgeImportStorageMaintenanceError("Knowledge storage reference must be a non-empty path.")
        candidate = Path(raw).expanduser()
        if ".." in candidate.parts:
            raise KnowledgeImportStorageMaintenanceError("Knowledge storage reference contains path traversal.")
        absolute = _absolute_path(candidate if candidate.is_absolute() else self._root / candidate)
        try:
            relative_text = os.path.relpath(absolute, self._root)
        except ValueError as exc:
            raise KnowledgeImportStorageMaintenanceError(
                "Knowledge storage reference is outside the owned root."
            ) from exc
        relative = Path(relative_text)
        if relative == Path(".") or relative.parts[0] == "..":
            raise KnowledgeImportStorageMaintenanceError("Knowledge storage reference is outside the owned root.")
        current = self._root
        for part in relative.parts:
            current /= part
            if _is_link_like(current):
                raise KnowledgeImportStorageMaintenanceError("Knowledge storage reference crosses a link-like path.")
        return relative, absolute

    def _iter_cas_directories(self, base: Path) -> Iterable[tuple[str, Path]]:
        for first in _safe_children(base) or ():
            if not _SHARD_PATTERN.fullmatch(first.name):
                continue
            for second in _safe_children(first) or ():
                if not _SHARD_PATTERN.fullmatch(second.name):
                    continue
                for candidate in _safe_children(second) or ():
                    digest = candidate.name
                    if (
                        _SHA256_PATTERN.fullmatch(digest)
                        and first.name == digest[:2]
                        and second.name == digest[2:4]
                        and _is_safe_directory(candidate)
                    ):
                        yield digest, candidate

    def _validate_root_topology(self) -> None:
        current = self._root
        while True:
            if _is_link_like(current):
                raise KnowledgeImportStorageMaintenanceError("Knowledge storage root crosses a link-like path.")
            if current.parent == current:
                break
            current = current.parent
        if self._root.exists() and not _is_safe_directory(self._root):
            raise KnowledgeImportStorageMaintenanceError("Knowledge storage root is not a safe directory.")

    def _validate_trash_topology(self) -> None:
        if not self._trash_root.exists() and not _is_link_like(self._trash_root):
            return
        if not _is_safe_directory(self._trash_root):
            raise KnowledgeImportStorageMaintenanceError("Knowledge Import trash is not a safe directory.")

    def _ensure_trash_root(self) -> None:
        self._validate_trash_topology()
        if not self._trash_root.exists():
            try:
                self._trash_root.mkdir(parents=False, exist_ok=False)
            except FileExistsError:
                pass
            except OSError as exc:
                raise KnowledgeImportStorageMaintenanceError("Knowledge Import trash could not be created.") from exc
        self._validate_trash_topology()

    def _quarantine(self, path: Path, *, kind: str, identity: str) -> bool:
        if _is_link_like(path) or not _is_direct_child_of_owned_tree(path, self._root):
            return False
        self._ensure_trash_root()
        token = f"{kind}-{identity}-{uuid4().hex}"
        if not _TRASH_TOKEN_PATTERN.fullmatch(token):
            raise KnowledgeImportStorageMaintenanceError("Knowledge Import trash token is invalid.")
        target = self._trash_root / token
        try:
            return _replace_with_retries(path, target)
        except OSError:
            return False

    def _recognized_trash_entries(self) -> tuple[Path, ...]:
        entries: list[Path] = []
        for path in _safe_children(self._trash_root) or ():
            match = _TRASH_TOKEN_PATTERN.fullmatch(path.name)
            if not match:
                continue
            kind = match.group(1) or match.group(4)
            identity = match.group(2) or match.group(5)
            if kind == "source-cas" and _is_recognized_source_cas(path, identity):
                entries.append(path)
            elif kind == "canonical-cas" and _is_recognized_canonical_bundle(path, identity):
                entries.append(path)
            elif kind == "source-stage" and _is_safe_regular_file(path):
                entries.append(path)
            elif kind == "canonical-stage" and _is_recognized_canonical_staging(path):
                entries.append(path)
        return tuple(entries)

    def _delete_recognized_trash(self) -> int:
        deleted = 0
        for path in self._recognized_trash_entries():
            if _remove_with_retries(path):
                deleted += 1
        return deleted


def _materialize_references(
    values: Iterable[str | os.PathLike[str]],
) -> tuple[str | os.PathLike[str], ...]:
    if isinstance(values, (str, os.PathLike)):
        raise KnowledgeImportStorageMaintenanceError("Knowledge storage references must be an iterable of paths.")
    try:
        return tuple(values)
    except TypeError as exc:
        raise KnowledgeImportStorageMaintenanceError("Knowledge storage references must be iterable.") from exc


def _absolute_path(value: str | os.PathLike[str]) -> Path:
    return Path(os.path.abspath(os.fspath(value)))


def _is_direct_child_of_owned_tree(path: Path, root: Path) -> bool:
    try:
        relative = path.relative_to(root)
    except ValueError:
        return False
    return bool(relative.parts) and relative.parts[0] in {"objects", "staging"}


def _is_link_like(path: Path) -> bool:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if stat.S_ISLNK(metadata.st_mode):
        return True
    is_junction = getattr(path, "is_junction", None)
    try:
        if bool(is_junction and is_junction()):
            return True
    except OSError:
        return True
    attributes = int(getattr(metadata, "st_file_attributes", 0))
    return os.name == "nt" and bool(attributes & _WINDOWS_REPARSE_POINT)


def _is_safe_directory(path: Path) -> bool:
    if _is_link_like(path):
        return False
    try:
        return stat.S_ISDIR(path.lstat().st_mode)
    except OSError:
        return False


def _is_safe_regular_file(path: Path) -> bool:
    if _is_link_like(path):
        return False
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def _safe_children(path: Path) -> tuple[Path, ...] | None:
    if not _is_safe_directory(path):
        return None
    try:
        return tuple(sorted(path.iterdir(), key=lambda child: child.name))
    except OSError:
        return None


def _is_source_file_name(value: str) -> bool:
    if value == "source":
        return True
    if not value.startswith("source."):
        return False
    suffix = value.removeprefix("source")
    return len(suffix) <= 12 and suffix == suffix.casefold() and suffix[1:].isalnum()


def _is_recognized_source_cas(path: Path, digest: str) -> bool:
    if not _SHA256_PATTERN.fullmatch(digest):
        return False
    children = _safe_children(path)
    if children is None or len(children) != 1:
        return False
    source = children[0]
    if not _is_source_file_name(source.name) or not _is_safe_regular_file(source):
        return False
    try:
        return bundle_format.sha256_file(source) == digest
    except OSError:
        return False


def _is_recognized_canonical_bundle(path: Path, digest: str) -> bool:
    if not _SHA256_PATTERN.fullmatch(digest):
        return False
    children = _safe_children(path)
    if children is None:
        return False
    child_names = {child.name for child in children}
    if not bundle_format.BASE_FILES.issubset(child_names) or not child_names.issubset(
        bundle_format.BASE_FILES | {"assets"}
    ):
        return False
    try:
        decoded = bundle_format.decode(path, _read_regular_bounded, expected_envelope_sha256=digest)
        # Cleanup must prove ownership, including the envelope version, before deleting.
        if decoded.envelope.get("schema_version") != bundle_format.CANONICAL_SCHEMA_VERSION:
            return False
        return _stored_assets_match(path, decoded.assets)
    except OSError, ValueError, json.JSONDecodeError, zstandard.ZstdError:
        return False


def _stored_assets_match(path: Path, assets: list[dict[str, Any]]) -> bool:
    assets_root = path / "assets"
    children = _safe_children(assets_root)
    if children is None:
        return not assets and not assets_root.exists() and not _is_link_like(assets_root)
    expected_names = {PurePosixPath(str(descriptor["relative_path"])).parts[1] for descriptor in assets}
    if {child.name for child in children} != expected_names:
        return False
    descriptors_by_name = {
        PurePosixPath(str(descriptor["relative_path"])).parts[1]: descriptor for descriptor in assets
    }
    for child in children:
        descriptor = descriptors_by_name[child.name]
        if not _is_safe_regular_file(child):
            return False
        try:
            if child.stat().st_size != descriptor["size"]:
                return False
            if bundle_format.sha256_file(child) != descriptor["sha256"]:
                return False
        except OSError:
            return False
    return True


def _is_recognized_canonical_staging(path: Path) -> bool:
    children = _safe_children(path)
    if children is None:
        return False
    for child in children:
        if child.name == "assets":
            assets = _safe_children(child)
            if assets is None or any(
                not _CANONICAL_ASSET_PATTERN.fullmatch(asset.name) or not _is_safe_regular_file(asset)
                for asset in assets
            ):
                return False
        elif child.name not in bundle_format.BASE_FILES or not _is_safe_regular_file(child):
            return False
    return True


def _read_regular_bounded(path: Path, maximum_bytes: int) -> bytes:
    if not _is_safe_regular_file(path):
        raise ValueError("unsafe file")
    size = path.stat().st_size
    if size < 1 or size > maximum_bytes:
        raise ValueError("file size")
    with path.open("rb") as stream:
        payload = stream.read(maximum_bytes + 1)
    if len(payload) != size or len(payload) > maximum_bytes:
        raise ValueError("file size")
    return payload


def _replace_with_retries(source: Path, target: Path) -> bool:
    for attempt in range(len(_SHARING_RETRY_DELAYS) + 1):
        try:
            os.replace(source, target)
            return True
        except FileNotFoundError:
            return False
        except OSError as exc:
            if not _is_windows_sharing_violation(exc) or attempt >= len(_SHARING_RETRY_DELAYS):
                raise
            _discard_exception_traceback(exc)
            gc.collect()
            time.sleep(_SHARING_RETRY_DELAYS[attempt])
    return False


def _remove_with_retries(path: Path) -> bool:
    for attempt in range(len(_SHARING_RETRY_DELAYS) + 1):
        try:
            if _is_link_like(path):
                return False
            if _is_safe_directory(path):
                shutil.rmtree(path)
            elif _is_safe_regular_file(path):
                path.unlink()
            else:
                return not path.exists() and not _is_link_like(path)
            return True
        except FileNotFoundError:
            return True
        except OSError as exc:
            retryable = _is_windows_sharing_violation(exc)
            _discard_exception_traceback(exc)
            if not retryable or attempt >= len(_SHARING_RETRY_DELAYS):
                return False
            gc.collect()
            time.sleep(_SHARING_RETRY_DELAYS[attempt])
    return False


def _is_windows_sharing_violation(exc: OSError) -> bool:
    return getattr(exc, "winerror", None) in _WINDOWS_SHARING_VIOLATIONS or isinstance(exc, PermissionError)


def _discard_exception_traceback(exc: Exception) -> None:
    exc.__traceback__ = None
    exc.__cause__ = None
    exc.__context__ = None
