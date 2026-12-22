"""Install and expose only the two Python packages from the frozen vector catalog."""

from __future__ import annotations

import hashlib
import importlib
import os
import sys
import threading
import time
import urllib.request
from collections.abc import Callable, Sequence
from importlib.machinery import ModuleSpec, PathFinder, SourceFileLoader
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from types import CodeType, ModuleType
from typing import Annotated, Literal
from zipfile import ZipFile

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..config import get_app_paths
from ..release_config import load_release_config
from ..single_instance import SingleInstanceError, SingleInstanceGuard

_PACKAGES = {"lancedb", "pyarrow"}
_INSTALL_LOCK = threading.Lock()
type _Progress = Callable[[int, int], None]
type _Cancelled = Callable[[], bool]
type _Sha256 = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class VectorRuntimeUnavailable(RuntimeError):
    """This process cannot safely use the vector component."""


class VectorRuntimeCancelled(VectorRuntimeUnavailable):
    """The operation which requested the component was cancelled."""


class _Catalog(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal[1]
    artifact_name: str
    artifact_sha256: _Sha256
    artifact_bytes: int = Field(gt=0)
    files: dict[str, _Sha256]

    @model_validator(mode="after")
    def validate_files(self) -> _Catalog:
        if self.artifact_name != f"xenix-vector-{self.artifact_sha256}.zip":
            raise ValueError("Vector component identity does not match its digest.")
        if not all(f"{name}/__init__.py" in self.files for name in _PACKAGES):
            raise ValueError("Incomplete vector component.")
        for name in self.files:
            path = PureWindowsPath(name)
            if (
                len(path.parts) < 2
                or path.parts[0] not in _PACKAGES | {"pyarrow.libs"}
                or path.anchor
                or path.as_posix() != name
                or ".." in path.parts
                or ":" in name
                or path.suffix == ".pyc"
                or any(part.endswith((".", " ")) for part in path.parts)
            ):
                raise ValueError("Unsafe vector component path.")
        return self


class _SourceLoader(SourceFileLoader):
    def __init__(self, fullname: str, path: str, digest: str) -> None:
        super().__init__(fullname, path)
        self.digest = digest

    def get_code(self, fullname: str) -> CodeType:
        # Imports can be lazy. Only compile verified source bytes, never
        # consume or write interpreter caches in this shared directory.
        data = self.get_data(self.path)
        if hashlib.sha256(data).hexdigest() != self.digest:
            raise ImportError("Vector component module changed after verification.", name=fullname)
        return self.source_to_code(data, self.path)


class _VectorFinder:
    """Do not make a writable cache directory a general Python search path."""

    def __init__(self, root: Path, catalog: _Catalog) -> None:
        self.root = root
        self.origins = {str(root / name): digest for name, digest in catalog.files.items()}

    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None = None,
        target: ModuleType | None = None,
    ) -> ModuleSpec | None:
        if fullname.partition(".")[0] not in _PACKAGES:
            return None
        spec = PathFinder.find_spec(fullname, path if path is not None else [str(self.root)], target)
        if spec is None:
            return None
        if spec.origin is None or spec.origin not in self.origins:
            raise ModuleNotFoundError(fullname, name=fullname)
        if isinstance(spec.loader, SourceFileLoader):
            spec.loader = _SourceLoader(fullname, spec.origin, self.origins[spec.origin])
        return spec


def _check_cancelled(cancelled: _Cancelled | None) -> None:
    if cancelled is not None and cancelled():
        raise VectorRuntimeCancelled("Vector component installation cancelled.")


def _verified(root: Path, catalog: _Catalog, cancelled: _Cancelled | None) -> bool:
    # Reject unexpected files (including shadow modules and DLLs) and never
    # traverse a link in the candidate tree. A stale or partial cache is repairable.
    if not root.is_dir():
        return False
    pending = [root]
    verified = 0
    while pending:
        for entry in pending.pop().iterdir():
            _check_cancelled(cancelled)
            if entry.is_symlink() or entry.is_junction():
                return False
            if entry.is_dir():
                pending.append(entry)
                continue
            expected = catalog.files.get(entry.relative_to(root).as_posix())
            if expected is None or not entry.is_file():
                return False
            with entry.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                    return False
            verified += 1
    return verified == len(catalog.files)


def _install(
    generation: Path,
    catalog: _Catalog,
    progress: _Progress | None,
    cancelled: _Cancelled | None,
) -> None:
    local = os.environ.get("XENIX_VECTOR_SMOKE_ARCHIVE")
    url = load_release_config().artifact_url(catalog.artifact_name)
    if not local and not url:
        raise VectorRuntimeUnavailable("No source for the vector component.")
    with TemporaryDirectory(dir=generation.parent) as staging:
        archive = Path(staging) / catalog.artifact_name
        digest = hashlib.sha256()
        total = 0
        if progress:
            progress(0, catalog.artifact_bytes)
        _check_cancelled(cancelled)
        source = Path(local).open("rb") if local else urllib.request.urlopen(url, timeout=10)
        with source, archive.open("xb") as output:
            while chunk := source.read(512 * 1024):
                _check_cancelled(cancelled)
                total += len(chunk)
                if total > catalog.artifact_bytes:
                    raise VectorRuntimeUnavailable("Oversized vector component.")
                digest.update(chunk)
                output.write(chunk)
                if progress:
                    progress(total, catalog.artifact_bytes)
        if total != catalog.artifact_bytes or digest.hexdigest() != catalog.artifact_sha256:
            raise VectorRuntimeUnavailable("Vector component download failed verification.")

        candidate = Path(staging) / "files"
        with ZipFile(archive) as package:
            members = package.namelist()
            if len(members) != len(catalog.files) or set(members) != catalog.files.keys():
                raise VectorRuntimeUnavailable("Vector component contents differ from catalog.")
            for member in members:
                _check_cancelled(cancelled)
                package.extract(member, candidate)
        if not _verified(candidate, catalog, cancelled):
            raise VectorRuntimeUnavailable("Vector component files failed verification.")
        if generation.exists():
            # Retain any previous generation until its replacement has passed.
            generation.rename(Path(staging) / "damaged")
        candidate.rename(generation)


def uses_external_vector_runtime() -> bool:
    # macOS signs the native extensions inside the app bundle.
    return bool(getattr(sys, "frozen", False)) and sys.platform != "darwin"


def mount_vector_runtime(
    *,
    download: bool = True,
    progress: _Progress | None = None,
    cancelled: _Cancelled | None = None,
) -> None:
    """Attach a verified generation without importing pandas or either engine."""
    if not uses_external_vector_runtime() or any(isinstance(finder, _VectorFinder) for finder in sys.meta_path):
        return
    while not _INSTALL_LOCK.acquire(timeout=0.1 if download else 0):
        if not download:
            raise VectorRuntimeUnavailable("Vector component installation in progress.")
        _check_cancelled(cancelled)
    try:
        if any(isinstance(finder, _VectorFinder) for finder in sys.meta_path):
            return
        if any(sys.modules.get(name) is not None for name in _PACKAGES):
            raise VectorRuntimeUnavailable("Vector packages were loaded outside the verified component.")
        paths = get_app_paths()
        catalog = _Catalog.model_validate_json((paths.resources / "vector_catalog.json").read_bytes())
        root = paths.cache.absolute() / "vector"
        if paths.cache.is_symlink() or paths.cache.is_junction() or root.is_symlink() or root.is_junction():
            raise VectorRuntimeUnavailable("Unsafe vector component cache.")
        generation = root / catalog.artifact_sha256
        # The GUI and spawned evaluation workers can share an application home.
        key = hashlib.sha256(str(generation.resolve()).casefold().encode()).hexdigest()
        while True:
            _check_cancelled(cancelled)
            try:
                guard = SingleInstanceGuard(f"Local\\dev.lanzhijiang.xenix.vector.{key}")
                break
            except SingleInstanceError:
                if not download:
                    raise VectorRuntimeUnavailable("Vector component installation in progress.") from None
                time.sleep(0.1)
        try:
            if generation.is_symlink() or generation.is_junction():
                raise VectorRuntimeUnavailable("Unsafe vector component generation.")
            if not _verified(generation, catalog, cancelled):
                if not download:
                    raise VectorRuntimeUnavailable("Vector component is not installed.")
                root.mkdir(parents=True, exist_ok=True)
                _install(generation, catalog, progress, cancelled)
            sys.meta_path.insert(0, _VectorFinder(generation, catalog))
        finally:
            guard.close()
    except VectorRuntimeUnavailable:
        raise
    except Exception as exc:
        raise VectorRuntimeUnavailable("Vector component could not be installed.") from exc
    finally:
        _INSTALL_LOCK.release()


def ensure_vector_runtime(
    *,
    download: bool = True,
    progress: _Progress | None = None,
    cancelled: _Cancelled | None = None,
) -> None:
    """Make both engines usable before checking an index or requesting embeddings."""
    mount_vector_runtime(download=download, progress=progress, cancelled=cancelled)
    try:
        importlib.import_module("pyarrow")
        importlib.import_module("lancedb")
    except Exception as exc:
        raise VectorRuntimeUnavailable("Vector component could not be loaded.") from exc
