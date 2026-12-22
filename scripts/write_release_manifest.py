from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import tomllib
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.windows_release import windows_release  # noqa: E402


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _optional_positive_int(name: str) -> int | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    value = int(raw)
    if value < 1:
        raise RuntimeError(f"{name} must be a positive integer.")
    return value


def _runtime_artifact(directory: Path, catalog: dict, artifact_type: str) -> dict:
    name = catalog["artifact_name"]
    if not isinstance(name, str) or name in {"", ".", ".."} or Path(name).name != name:
        raise RuntimeError(f"Unsafe runtime artifact name for {directory.name}.")
    archive = directory / name
    if (
        not archive.is_file()
        or archive.stat().st_size != catalog["artifact_bytes"]
        or _sha256(archive) != catalog["artifact_sha256"]
    ):
        raise RuntimeError(f"{directory.name} runtime artifact does not match its catalog.")
    return {
        "type": artifact_type,
        "path": f"{directory.name}/{name}",
        "name": name,
        "bytes": catalog["artifact_bytes"],
        "sha256": catalog["artifact_sha256"],
    }


def _desktop_artifacts(directory: Path, feeds: tuple[str, ...]) -> list[dict[str, object]]:
    artifacts: list[dict[str, object]] = []
    for path in sorted(directory.glob("*")):
        if path.is_file():
            artifact_type = "update_feed" if path.name in feeds else "desktop_release"
            artifacts.append(
                {
                    "type": artifact_type,
                    "path": f"velopack/{path.name}",
                    "name": path.name,
                    "bytes": path.stat().st_size,
                    "sha256": _sha256(path),
                }
            )
    return artifacts


def _ocr_artifact(dist: Path) -> dict[str, object]:
    catalog_path = dist / "knowledge-ocr" / "runtime_catalog.json"
    if not catalog_path.is_file():
        raise RuntimeError("Knowledge OCR runtime catalog is missing from the release.")
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    if not isinstance(catalog, dict) or catalog.keys() != {
        "schema_version",
        "artifact_name",
        "artifact_bytes",
        "artifact_sha256",
        "protocol_version",
        "runtime_id",
        "model_pack_id",
    }:
        raise RuntimeError("Knowledge OCR runtime catalog shape is invalid.")
    return _runtime_artifact(catalog_path.parent, catalog, "knowledge_ocr_runtime")



def _vector_artifact(dist: Path, executable: str) -> dict[str, object]:
    vector_path = dist / "knowledge-vector" / "vector_catalog.json"
    embedded = dist / Path(executable).stem / "_internal" / "xenix" / "resources" / vector_path.name
    if not vector_path.is_file() or not embedded.is_file():
        raise RuntimeError("Knowledge vector runtime catalog is missing from the release.")
    data = vector_path.read_bytes()
    if embedded.read_bytes() != data:
        raise RuntimeError("Knowledge vector runtime catalog differs from the packaged copy.")
    vector = json.loads(data)
    if (
        not isinstance(vector, dict)
        or vector.keys() != {"schema_version", "artifact_name", "artifact_bytes", "artifact_sha256", "files"}
        or vector["schema_version"] != 1
        or not isinstance(vector["files"], dict)
        or not vector["files"]
        or vector["artifact_name"] != f"xenix-vector-{vector['artifact_sha256']}.zip"
    ):
        raise RuntimeError("Knowledge vector runtime catalog identity is invalid.")
    return _runtime_artifact(vector_path.parent, vector, "knowledge_vector_runtime")


def collect_artifacts(dist: Path, edition: str = "self-hosted") -> list[dict[str, object]]:
    target = windows_release(edition)
    return [
        *_desktop_artifacts(dist / "velopack", target.feeds),
        _ocr_artifact(dist),
        _vector_artifact(dist, target.executable),
    ]


def write_manifest(root: Path, commit: str, edition: str = "self-hosted") -> Path:
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    release = tomllib.loads((root / "release.toml").read_text(encoding="utf-8"))
    configured_commit = os.environ.get("XENIX_BUILD_COMMIT", "").strip().lower()
    if configured_commit and configured_commit != commit:
        raise RuntimeError(
            "Release manifest commit does not match the packaged build commit."
        )
    artifacts = collect_artifacts(root / "dist", edition)
    tag = os.environ.get("XENIX_RELEASE_TAG", "").strip() or None
    promotion_pr = _optional_positive_int("XENIX_PROMOTION_PR")
    repository = os.environ.get("GITHUB_REPOSITORY", "").strip() or None
    run_id = _optional_positive_int("GITHUB_RUN_ID")
    run_attempt = _optional_positive_int("GITHUB_RUN_ATTEMPT")
    if os.environ.get("XENIX_PUBLIC_RELEASE_BUILD") == "1":
        expected_tag = f"v{project['version']}"
        if tag != expected_tag or repository is None:
            raise RuntimeError(
                "Public release manifest requires the exact release tag "
                "and GitHub repository identity."
            )
        if run_id is None or run_attempt is None:
            raise RuntimeError(
                "Public release manifest requires GitHub workflow run identity."
            )
    manifest = {
        "schema_version": 4,
        "edition": edition,
        "version": project["version"],
        "commit": commit,
        "release": {
            "protocol_version": release["release"]["protocol_version"],
            "tag": tag,
            "promotion_pr": promotion_pr,
        },
        "workflow": {
            "repository": repository,
            "run_id": run_id,
            "run_attempt": run_attempt,
        },
        "unsigned": True,
        "packaged_smoke": "passed",
        "python": platform.python_version(),
        "platform": platform.platform(),
        "toolchain": release["toolchain"],
        "release_toml_sha256": _sha256(root / "release.toml"),
        "lock_sha256": _sha256(root / "pdm.lock"),
        "artifacts": artifacts,
    }
    destination = root / "dist" / "release-manifest.json"
    destination.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return destination


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--edition", choices=("consumer", "self-hosted"), default="self-hosted")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True).stdout.strip()
    print(write_manifest(root, commit, args.edition))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
