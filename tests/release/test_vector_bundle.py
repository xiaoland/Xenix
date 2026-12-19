from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from zipfile import ZIP_LZMA, ZipFile

import pytest

from scripts.vector_bundle import write_vector_bundle


def test_vector_identity_tracks_content_not_builder_paths_or_timestamps(tmp_path: Path) -> None:
    files = {}
    for package in ("lancedb", "pyarrow"):
        directory = tmp_path / package
        directory.mkdir()
        for name in ("__init__.py", "native.pyd"):
            file = directory / name
            file.write_bytes(f"{package}/{name}".encode())
            files[f"{package}/{name}"] = file

    catalog = json.loads(write_vector_bundle(files, tmp_path / "release").read_bytes())
    archive = tmp_path / "release" / catalog["artifact_name"]
    assert archive.name == f"xenix-vector-{hashlib.sha256(archive.read_bytes()).hexdigest()}.zip"
    assert catalog["artifact_bytes"] == archive.stat().st_size
    with ZipFile(archive) as bundle:
        assert set(bundle.namelist()) == set(catalog["files"]) == set(files)
        for member in bundle.infolist():
            assert member.compress_type == ZIP_LZMA
            assert hashlib.sha256(bundle.read(member)).hexdigest() == catalog["files"][member.filename]
    for file in files.values():
        os.utime(file, (1_000_000_000, 1_000_000_000))
    second = write_vector_bundle(dict(reversed(files.items())), tmp_path / "retry")
    assert json.loads(second.read_bytes()) == catalog

    files["pyarrow/native.pyd"].write_bytes(b"new engine")
    assert json.loads(write_vector_bundle(files, tmp_path / "retry").read_bytes())["artifact_name"] != archive.name
    del files["lancedb/native.pyd"]
    with pytest.raises(RuntimeError, match="lancedb"):
        write_vector_bundle(files, tmp_path / "incomplete")
