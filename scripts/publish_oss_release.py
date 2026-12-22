from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from uuid import uuid4

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.oss_release_store import OssReleaseStore  # noqa: E402
from scripts.windows_release import WindowsRelease, windows_release  # noqa: E402

MANIFEST_SCHEMA_VERSION = 4
RELEASE_PROTOCOL_VERSION = 1
ARTIFACT_TYPES = {"desktop_release", "update_feed", "knowledge_ocr_runtime", "knowledge_vector_runtime"}
_COMMIT_PATTERN = re.compile(r"[0-9a-f]{40}")
_STABLE_SEMVER_PATTERN = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_sha256(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and not set(value) - set("0123456789abcdef")
    )


def file_digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def _stable_semver(value: str) -> tuple[int, int, int]:
    match = _STABLE_SEMVER_PATTERN.fullmatch(value)
    if not match:
        raise RuntimeError(
            f"Public releases require stable SemVer X.Y.Z, found {value!r}."
        )
    return tuple(int(part) for part in match.groups())


def current_release_version(data: bytes) -> str | None:
    document = json.loads(data)
    assets = document.get("Assets") if isinstance(document, dict) else None
    if not isinstance(assets, list):
        raise RuntimeError("Published canonical release feed shape is invalid.")
    versions = {
        str(item.get("Version"))
        for item in assets
        if isinstance(item, dict) and item.get("Version")
    }
    if not versions:
        return None
    return max(versions, key=_stable_semver)


def public_feed_data(
    name: str,
    release_data: bytes,
    artifact_names: set[str],
) -> bytes:
    if not name.startswith("assets."):
        return release_data
    assets = json.loads(release_data)
    if not isinstance(assets, list):
        raise RuntimeError("Velopack assets feed shape is invalid.")
    retained = [
        asset
        for asset in assets
        if isinstance(asset, dict)
        and str(asset.get("RelativeFileName") or "") in artifact_names
    ]
    if retained == assets:
        return release_data
    return json.dumps(
        retained,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")


def validated_artifacts(
    manifest: object,
    *,
    expected_tag: str,
    expected_commit: str,
    expected_promotion_pr: int | None,
    expected_repository: str | None = None,
    allow_legacy_cleanup: bool = False,
) -> list[dict]:
    schemas = (3, MANIFEST_SCHEMA_VERSION) if allow_legacy_cleanup else (MANIFEST_SCHEMA_VERSION,)
    if not isinstance(manifest, dict) or manifest.get("schema_version") not in schemas:
        raise RuntimeError("Release manifest schema is unsupported.")
    version = manifest.get("version")
    release = manifest.get("release")
    workflow = manifest.get("workflow")
    if (
        not isinstance(version, str)
        or expected_tag != f"v{version}"
        or manifest.get("commit") != expected_commit
        or manifest.get("unsigned") is not True
        or manifest.get("packaged_smoke") != "passed"
        or not isinstance(release, dict)
        or release.keys() != {"protocol_version", "tag", "promotion_pr"}
        or release.get("protocol_version") != RELEASE_PROTOCOL_VERSION
        or release.get("tag") != expected_tag
        or (
            expected_promotion_pr is not None
            and release.get("promotion_pr") != expected_promotion_pr
        )
        or not isinstance(workflow, dict)
        or workflow.keys() != {"repository", "run_id", "run_attempt"}
        or type(workflow.get("run_id")) is not int
        or workflow["run_id"] < 1
        or type(workflow.get("run_attempt")) is not int
        or workflow["run_attempt"] < 1
        or not isinstance(manifest.get("toolchain"), dict)
        or not manifest["toolchain"]
        or not _is_sha256(manifest.get("release_toml_sha256"))
        or not _is_sha256(manifest.get("lock_sha256"))
    ):
        raise RuntimeError("Release manifest identity or unsigned boundary is invalid.")
    if expected_repository is not None and workflow.get("repository") != expected_repository:
        raise RuntimeError("Release manifest repository identity is invalid.")
    _stable_semver(version)
    if not _COMMIT_PATTERN.fullmatch(expected_commit):
        raise RuntimeError("Expected release commit identity is invalid.")

    return _validate_artifact_inventory(manifest.get("artifacts"), schema_version=manifest["schema_version"])


def _validate_artifact_inventory(artifacts: object, *, schema_version: int) -> list[dict]:
    if not isinstance(artifacts, list) or not artifacts:
        raise RuntimeError("Release manifest has no artifacts.")
    validated: list[dict] = []
    names: set[str] = set()
    ocr_count = 0
    vector_count = 0
    for item in artifacts:
        if not isinstance(item, dict) or item.keys() != {
            "type",
            "path",
            "name",
            "bytes",
            "sha256",
        }:
            raise RuntimeError("Release artifact shape is invalid.")
        artifact_type = item["type"]
        name = item["name"]
        raw_path = item["path"]
        if not isinstance(raw_path, str) or not raw_path:
            raise RuntimeError("Release artifact identity is invalid.")
        relative = PurePosixPath(raw_path)
        if (
            artifact_type not in ARTIFACT_TYPES
            or not isinstance(name, str)
            or not name
            or name in {".", ".."}
            or "/" in name
            or "\\" in name
            or relative.is_absolute()
            or ".." in relative.parts
            or relative.name != name
            or name in names
            or type(item["bytes"]) is not int
            or item["bytes"] < 1
            or not _is_sha256(item["sha256"])
        ):
            raise RuntimeError("Release artifact identity is invalid.")
        names.add(name)
        ocr_count += artifact_type == "knowledge_ocr_runtime"
        if artifact_type == "knowledge_vector_runtime":
            if name != f"xenix-vector-{item['sha256']}.zip" or raw_path != f"knowledge-vector/{name}":
                raise RuntimeError("Knowledge vector runtime artifact identity is invalid.")
            vector_count += 1
        validated.append(item)
    if ocr_count != 1:
        raise RuntimeError("Release must contain exactly one Knowledge OCR runtime.")
    if vector_count != (0 if schema_version == 3 else 1):
        raise RuntimeError("Knowledge vector runtime count is invalid for this manifest schema.")
    return validated


def partition_artifacts(
    artifacts: list[dict], target: WindowsRelease, version: str,
) -> tuple[list[dict], dict[str, dict], dict]:
    feed_names = set(target.feeds)
    feeds = {
        item["name"]: item
        for item in artifacts
        if item["name"] in feed_names
    }
    setups = [
        item
        for item in artifacts
        if item["type"] == "desktop_release"
        and item["name"].endswith("-Setup.exe")
    ]
    if len(setups) != 1:
        raise RuntimeError("Release must contain exactly one Windows Setup.")
    package = f"{target.pack_id}-{version}-{target.channel}-full.nupkg"
    if (setups[0]["name"] != f"{target.pack_id}-{target.channel}-Setup.exe"
            or not any(item["name"] == package for item in artifacts)):
        raise RuntimeError("Windows Setup or full package belongs to a different edition or version.")
    if set(feeds) != feed_names or any(
        item["type"] != "update_feed" for item in feeds.values()
    ):
        raise RuntimeError("Release update feed set is invalid.")
    excluded_names = feed_names | {setups[0]["name"]}
    immutable = [item for item in artifacts if item["name"] not in excluded_names]
    if not immutable:
        raise RuntimeError("Release has no immutable package artifacts.")
    return immutable, feeds, setups[0]


@dataclass(frozen=True)
class PublicationPlan:
    target: WindowsRelease
    root: Path
    manifest_path: Path
    manifest: dict
    artifacts: list[dict]
    immutable: list[dict]
    feeds: dict[str, dict]
    setup: dict

    @property
    def version(self) -> str:
        return str(self.manifest["version"])

    @property
    def tag(self) -> str:
        return str(self.manifest["release"]["tag"])


@dataclass(frozen=True)
class PublicationResult:
    history_prefix: str
    publication_seconds: float
    visibility_seconds: float


def build_plan(
    root: Path,
    *,
    manifest_path: Path,
    expected_tag: str,
    expected_commit: str,
    expected_promotion_pr: int | None,
    expected_repository: str | None,
    edition: str = "self-hosted",
) -> PublicationPlan:
    manifest_path = manifest_path.resolve()
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("Release manifest cannot be read.") from exc
    artifacts = validated_artifacts(
        manifest,
        expected_tag=expected_tag,
        expected_commit=expected_commit,
        expected_promotion_pr=expected_promotion_pr,
        expected_repository=expected_repository,
    )
    if manifest.get("edition", "self-hosted") != edition:
        raise RuntimeError("Release manifest edition does not match the requested target.")
    target = windows_release(edition)
    immutable, feeds, setup = partition_artifacts(artifacts, target, manifest["version"])
    return PublicationPlan(
        target=target,
        root=root.resolve(),
        manifest_path=manifest_path,
        manifest=manifest,
        artifacts=artifacts,
        immutable=immutable,
        feeds=feeds,
        setup=setup,
    )


def _artifact_path(plan: PublicationPlan, item: dict) -> Path:
    relative = PurePosixPath(item["path"])
    return plan.root / "dist" / Path(*relative.parts)


def verify_local_artifacts(plan: PublicationPlan) -> None:
    for item in plan.artifacts:
        path = _artifact_path(plan, item)
        if (
            not path.is_file()
            or path.stat().st_size != item["bytes"]
            or file_digest(path) != item["sha256"]
        ):
            raise RuntimeError(f"Local release artifact verification failed: {item['name']}")


def _history_prefix(plan: PublicationPlan) -> str:
    workflow = plan.manifest["workflow"]
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return (
        f"{plan.target.prefix}publication-history/"
        f"{plan.tag}/{workflow['run_id']}-{workflow['run_attempt']}-"
        f"{stamp}-{uuid4().hex[:8]}"
    )


def publish_release(plan: PublicationPlan, store: OssReleaseStore) -> PublicationResult:
    print("phase=verify-local-artifacts", flush=True)
    verify_local_artifacts(plan)
    target = plan.target
    canonical_key = f"{target.prefix}{target.feeds[-1]}"
    if store.exists(canonical_key):
        current = current_release_version(store.read(canonical_key))
        if current is not None and _stable_semver(current) > _stable_semver(plan.version):
            raise RuntimeError(
                f"Release version regression is forbidden: {plan.version} < {current}."
            )

    publication_started = time.monotonic()
    print("phase=publish-immutable-artifacts", flush=True)
    for item in plan.immutable:
        key = f"{target.prefix}{item['name']}"
        store.upload_file(
            key,
            _artifact_path(plan, item),
            immutable=True,
        )
        store.verify_public(key, item["sha256"])

    manifest_data = plan.manifest_path.read_bytes()
    manifest_key = f"{target.prefix}release-manifests/{plan.tag}.json"
    store.put_bytes_immutable(manifest_key, manifest_data)
    store.verify_public(manifest_key, digest(manifest_data))

    visibility_started = time.monotonic()
    history_prefix = _history_prefix(plan)
    mutable_keys = [
        f"{target.prefix}{plan.setup['name']}",
        f"{target.prefix}Xenix-Setup.exe",
        *(f"{target.prefix}{name}" for name in target.feeds),
    ]
    print(f"phase=snapshot-live-projections history={history_prefix}", flush=True)
    for key in mutable_keys:
        if store.exists(key):
            store.copy(
                key,
                f"{history_prefix}/{key.removeprefix(target.prefix)}",
                immutable=True,
            )

    print("phase=publish-setup-projections", flush=True)
    generated_setup_key = f"{target.prefix}{plan.setup['name']}"
    store.upload_file(
        generated_setup_key,
        _artifact_path(plan, plan.setup),
        immutable=False,
        cache_control="no-cache",
    )
    store.verify_public(generated_setup_key, plan.setup["sha256"])
    store.require_no_cache(generated_setup_key)
    alias_key = f"{target.prefix}Xenix-Setup.exe"
    store.copy(
        generated_setup_key,
        alias_key,
        immutable=False,
        cache_control="no-cache",
    )
    store.verify_public(alias_key, plan.setup["sha256"])
    store.require_no_cache(alias_key)

    print("phase=publish-feeds", flush=True)
    artifact_names = {item["name"] for item in plan.artifacts}
    for name in target.feeds:
        item = plan.feeds[name]
        source = _artifact_path(plan, item).read_bytes()
        data = public_feed_data(name, source, artifact_names)
        key = f"{target.prefix}{name}"
        store.put_bytes_mutable(key, data)
        store.verify_public(key, digest(data))
        store.require_no_cache(key)
        print(f"feed_published name={name} sha256={digest(data)}", flush=True)

    print(f"published_version={plan.version}")
    print(f"published_tag={plan.tag}")
    print(f"rollback_history={history_prefix}/")
    completed = time.monotonic()
    return PublicationResult(
        history_prefix=history_prefix,
        publication_seconds=round(completed - publication_started, 2),
        visibility_seconds=round(completed - visibility_started, 2),
    )


def _write_publication_evidence(
    plan: PublicationPlan,
    result: PublicationResult,
) -> Path:
    destination = plan.root / "dist" / "release-publication-timing.json"
    payload = {
        "schema_version": 1,
        "version": plan.version,
        "tag": plan.tag,
        "commit": plan.manifest["commit"],
        "promotion_pr": plan.manifest["release"]["promotion_pr"],
        "workflow": plan.manifest["workflow"],
        "publication_seconds": result.publication_seconds,
        "visibility_seconds": result.visibility_seconds,
        "rollback_history": f"{result.history_prefix}/",
    }
    destination.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return destination


def _write_github_outputs(plan: PublicationPlan, result: PublicationResult) -> None:
    destination = os.environ.get("GITHUB_OUTPUT", "").strip()
    if not destination:
        return
    with Path(destination).open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(f"published_version={plan.version}\n")
        stream.write(f"published_tag={plan.tag}\n")
        stream.write(f"rollback_history={result.history_prefix}/\n")
        stream.write(f"publication_seconds={result.publication_seconds}\n")
        stream.write(f"visibility_seconds={result.visibility_seconds}\n")


def _optional_positive_int(raw: str) -> int | None:
    value = raw.strip()
    if not value:
        return None
    parsed = int(value)
    if parsed < 1:
        raise ValueError("promotion PR must be a positive integer when present")
    return parsed


def cleanup_orphans(tag: str, store: OssReleaseStore, edition: str = "self-hosted") -> None:
    """Remove a failed tag's own Velopack packages and immutable manifest."""
    if not tag.startswith("v"):
        raise RuntimeError("Release cleanup requires a vX.Y.Z tag.")
    version = tag[1:]
    target_version = _stable_semver(version)
    target = windows_release(edition)
    manifest_key = f"{target.prefix}release-manifests/{tag}.json"
    if not store.exists(manifest_key):
        print(f"cleanup_manifest_missing key={manifest_key}")
        return
    manifest = json.loads(store.read(manifest_key))
    if not isinstance(manifest, dict):
        raise RuntimeError("Release manifest is not an object.")
    artifacts = validated_artifacts(
        manifest,
        expected_tag=tag,
        expected_commit=str(manifest.get("commit", "")),
        expected_promotion_pr=None,
        allow_legacy_cleanup=True,
    )
    canonical_key = f"{target.prefix}{target.feeds[-1]}"
    if store.exists(canonical_key):
        current = current_release_version(store.read(canonical_key))
        if current is not None and target_version <= _stable_semver(current):
            raise RuntimeError(f"Cannot clean {tag}: canonical release is {current}.")

    if manifest.get("edition", "self-hosted") != edition:
        raise RuntimeError("Cannot clean a different edition.")
    package_prefix = f"{target.pack_id}-{version}-{target.channel}"
    package_names = {f"{package_prefix}-{kind}.nupkg" for kind in ("full", "delta")}
    keys = [
        f"{target.prefix}{item['name']}"
        for item in artifacts
        if item["type"] == "desktop_release"
        and item["name"] in package_names
        and item["path"] == f"velopack/{item['name']}"
    ] + [manifest_key]
    for key in keys:
        if store.exists(key):
            store.delete(key)
            print(f"cleanup_deleted key={key}")
        else:
            print(f"cleanup_absent key={key}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--cleanup-orphans",
        dest="cleanup_tag",
        default="",
        help="Delete a failed tag's versioned packages and manifest.",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=Path("dist/release-manifest.json"),
    )
    parser.add_argument("--tag", default=os.environ.get("XENIX_RELEASE_TAG", ""))
    parser.add_argument("--commit", default=os.environ.get("GITHUB_SHA", ""))
    parser.add_argument(
        "--promotion-pr",
        default=os.environ.get("XENIX_PROMOTION_PR", ""),
    )
    parser.add_argument(
        "--repository",
        default=os.environ.get("GITHUB_REPOSITORY", ""),
    )
    parser.add_argument("--edition", choices=("consumer", "self-hosted"), default="self-hosted")
    args = parser.parse_args()
    if args.cleanup_tag:
        store = OssReleaseStore.from_environment(
            checkpoint_root=Path("build") / "release-upload-checkpoints",
        )
        cleanup_orphans(args.cleanup_tag, store, args.edition)
        return 0
    promotion_pr = _optional_positive_int(args.promotion_pr)
    if not args.tag or not args.commit or not args.repository:
        raise RuntimeError(
            "Release tag, commit, and repository are required."
        )
    root = Path(__file__).resolve().parents[1]
    plan = build_plan(
        root,
        manifest_path=(root / args.manifest),
        expected_tag=args.tag,
        expected_commit=args.commit,
        expected_promotion_pr=promotion_pr,
        expected_repository=args.repository,
        edition=args.edition,
    )
    store = OssReleaseStore.from_environment(
        checkpoint_root=root / "build" / "release-upload-checkpoints",
    )
    result = publish_release(plan, store)
    _write_publication_evidence(plan, result)
    _write_github_outputs(plan, result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
