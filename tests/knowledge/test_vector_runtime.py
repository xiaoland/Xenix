from __future__ import annotations

import hashlib
import importlib
import io
import json
import sys
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from zipfile import ZIP_LZMA, ZipFile

import pytest

from xenix.config import get_app_paths
from xenix.release_config import ReleaseConfig
from xenix.services.vector_runtime import (
    VectorRuntimeCancelled,
    VectorRuntimeUnavailable,
    ensure_vector_runtime,
    mount_vector_runtime,
)


@pytest.fixture
def frozen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("XENIX_APP_HOME", str(tmp_path / "home"))
    monkeypatch.setattr("xenix.services.vector_runtime.uses_external_vector_runtime", lambda: True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "app"), raising=False)
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))
    modules = {
        name: module for name, module in sys.modules.copy().items() if name.partition(".")[0] in {"pyarrow", "lancedb"}
    }
    for name in modules:
        del sys.modules[name]
    try:
        yield tmp_path
    finally:
        for name in list(sys.modules):
            if name.partition(".")[0] in {"pyarrow", "lancedb"}:
                del sys.modules[name]
        sys.modules.update(modules)


@pytest.fixture
def bundle(frozen: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    files = {
        "pyarrow/__init__.py": b"from ._probe import value\n",
        "pyarrow/_probe.py": b"value = 42\n",
        "pyarrow/later.py": b"value = 43\n",
        "lancedb/__init__.py": b"from pyarrow import value\n",
    }
    archive = frozen / "archive.zip"
    with ZipFile(archive, "w", compression=ZIP_LZMA) as package:
        for name, payload in files.items():
            package.writestr(name, payload)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    catalog = {
        "schema_version": 1,
        "artifact_name": f"xenix-vector-{digest}.zip",
        "artifact_sha256": digest,
        "artifact_bytes": archive.stat().st_size,
        "files": {name: hashlib.sha256(payload).hexdigest() for name, payload in files.items()},
    }
    resources = get_app_paths().resources
    resources.mkdir(parents=True)
    (resources / "vector_catalog.json").write_text(json.dumps(catalog), encoding="utf-8")
    monkeypatch.setenv("XENIX_VECTOR_SMOKE_ARCHIVE", str(archive))
    return archive


def test_frozen_without_catalog_never_uses_ambient_packages(frozen: Path) -> None:
    with pytest.raises(VectorRuntimeUnavailable):
        ensure_vector_runtime()
    assert "pyarrow" not in sys.modules


def test_frozen_imports_only_verified_modules_without_polluting_cache(bundle: Path) -> None:
    with pytest.raises(VectorRuntimeUnavailable):
        ensure_vector_runtime(download=False)
    paths_before = list(sys.path)
    progress = []
    mount_vector_runtime(progress=lambda current, total: progress.append((current, total)))
    assert "pyarrow" not in sys.modules
    assert "lancedb" not in sys.modules
    total = bundle.stat().st_size
    assert progress[0] == (0, total)
    assert progress[-1] == (total, total)
    ensure_vector_runtime(download=False)
    assert sys.modules["lancedb"].value == 42
    assert sys.path == paths_before
    assert not list(get_app_paths().cache.rglob("*.pyc"))
    arrow = Path(sys.modules["pyarrow"].__file__).parent
    (arrow / "later.py").write_text("raise AssertionError('modified file was executed')")
    with pytest.raises(ImportError):
        importlib.import_module("pyarrow.later")
    (arrow / "unexpected.py").write_text("raise AssertionError('unverified file was executed')")
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("pyarrow.unexpected")


def test_reuse_offline_and_repair_without_loading_corrupt_cache(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    original_finders = list(sys.meta_path)
    mount_vector_runtime()
    module = next(get_app_paths().cache.rglob("_probe.py"))
    monkeypatch.setattr(sys, "meta_path", original_finders.copy())
    monkeypatch.setenv("XENIX_VECTOR_SMOKE_ARCHIVE", str(bundle.with_suffix(".missing")))
    mount_vector_runtime(download=False)
    monkeypatch.setattr(sys, "meta_path", original_finders.copy())
    shadow = module.with_name("unexpected.dll")
    shadow.write_bytes(b"unverified native module")
    with pytest.raises(VectorRuntimeUnavailable):
        ensure_vector_runtime(download=False)
    shadow.unlink()
    module.write_text("raise AssertionError('damaged cache was executed')\n")
    with pytest.raises(VectorRuntimeUnavailable):
        ensure_vector_runtime(download=False)
    with pytest.raises(VectorRuntimeUnavailable):
        ensure_vector_runtime()
    assert "pyarrow" not in sys.modules
    monkeypatch.setenv("XENIX_VECTOR_SMOKE_ARCHIVE", str(bundle))
    ensure_vector_runtime()
    assert sys.modules["pyarrow"].value == 42


def test_embedded_file_hashes_are_required_even_for_an_exact_archive(bundle: Path) -> None:
    catalog = get_app_paths().resources / "vector_catalog.json"
    data = json.loads(catalog.read_text(encoding="utf-8"))
    data["files"]["pyarrow/_probe.py"] = "a" * 64
    catalog.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(VectorRuntimeUnavailable):
        ensure_vector_runtime()
    assert "pyarrow" not in sys.modules
    assert not list(get_app_paths().cache.rglob("*.py"))


def test_download_integrity_cancel_and_retry(bundle: Path) -> None:
    original = bundle.read_bytes()
    bundle.write_bytes(b"X" + original[1:])
    with pytest.raises(VectorRuntimeUnavailable):
        ensure_vector_runtime()
    assert not list(get_app_paths().cache.rglob("*.py"))
    bundle.write_bytes(original)
    stop = threading.Event()
    with pytest.raises(VectorRuntimeCancelled):
        ensure_vector_runtime(progress=lambda *_: stop.set(), cancelled=stop.is_set)
    assert not list(get_app_paths().cache.rglob("*.py"))
    ensure_vector_runtime()
    assert sys.modules["pyarrow"].value == 42


def test_network_source_serializes_downloads_and_status_does_not_wait(
    bundle: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("XENIX_VECTOR_SMOKE_ARCHIVE")
    config = ReleaseConfig(releases_oss_public_url="https://example.invalid/releases")
    monkeypatch.setattr("xenix.services.vector_runtime.load_release_config", lambda: config)
    requested = []
    in_flight = threading.Event()
    resume = threading.Event()

    def receive(url: str, *, timeout: int) -> io.BytesIO:
        requested.append(url)
        in_flight.set()
        assert resume.wait(5)
        return io.BytesIO(bundle.read_bytes())

    monkeypatch.setattr("urllib.request.urlopen", receive)
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(mount_vector_runtime)
        assert in_flight.wait(5)
        try:
            second = pool.submit(mount_vector_runtime)
            status = pool.submit(mount_vector_runtime, download=False)
            with pytest.raises(VectorRuntimeUnavailable):
                status.result(timeout=2)
            cancelled = pool.submit(mount_vector_runtime, cancelled=lambda: True)
            with pytest.raises(VectorRuntimeCancelled):
                cancelled.result(timeout=2)
        finally:
            resume.set()
        first.result(timeout=5)
        second.result(timeout=5)
    digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
    assert requested == [f"https://example.invalid/releases/xenix-vector-{digest}.zip"]


@pytest.mark.parametrize("bad_name", ["../other.py", "pyarrow/../other.py", "C:/other.py", "pyarrow\\other.py"])
def test_unsafe_catalog_is_rejected_before_extraction(bundle: Path, bad_name: str) -> None:
    catalog = get_app_paths().resources / "vector_catalog.json"
    data = json.loads(catalog.read_text(encoding="utf-8"))
    data["files"][bad_name] = data["files"].pop("pyarrow/_probe.py")
    catalog.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(VectorRuntimeUnavailable):
        mount_vector_runtime()
    assert not get_app_paths().cache.exists()


@pytest.mark.parametrize("platform, external", [("darwin", False), ("win32", True)])
def test_frozen_engine_delivery(monkeypatch, platform, external):
    from xenix.services.vector_runtime import uses_external_vector_runtime

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", platform)
    assert uses_external_vector_runtime() is external
