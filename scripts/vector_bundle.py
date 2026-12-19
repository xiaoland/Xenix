"""Separate the optional vector engine after PyInstaller has resolved its dependencies."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from zipfile import ZIP_LZMA, ZipFile, ZipInfo


def write_vector_bundle(files: dict[str, Path], output: Path) -> Path:
    """Create a reproducible, content-addressed archive and its in-app trust anchor."""
    for package in ("lancedb", "pyarrow"):
        if f"{package}/__init__.py" not in files or not any(
            name.startswith(f"{package}/") and name.endswith(".pyd") for name in files
        ):
            raise RuntimeError(f"Vector component is missing the {package} Windows runtime.")

    output.mkdir(parents=True, exist_ok=True)
    archive = output / "vector.zip.tmp"
    hashes: dict[str, str] = {}
    with ZipFile(archive, "w") as bundle:
        for name, path in sorted(files.items()):
            data = path.read_bytes()
            hashes[name] = hashlib.sha256(data).hexdigest()
            # ZipInfo's fixed epoch avoids cache misses from package installation times.
            bundle.writestr(ZipInfo(name), data, compress_type=ZIP_LZMA)
    with archive.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    target = archive.replace(output / f"xenix-vector-{digest}.zip")
    catalog = output / "vector_catalog.json"
    catalog.write_text(
        json.dumps({
            "schema_version": 1,
            "artifact_name": target.name,
            "artifact_bytes": target.stat().st_size,
            "artifact_sha256": digest,
            "files": hashes,
        }, sort_keys=True),
        encoding="utf-8",
    )
    print(f"Vector component: {target.name} ({target.stat().st_size:,} bytes)", flush=True)
    return catalog
