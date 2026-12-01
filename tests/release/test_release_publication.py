from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

from tests.support.paths import project_script

import pytest


def _load_script(name: str):
    path = project_script(f"{name}.py")
    spec = importlib.util.spec_from_file_location(f"xenix_{name}_for_test", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


publish_release = _load_script("publish_oss_release")


def _release_fixture(tmp_path: Path, *, version: str = "1.2.0"):
    commit = "a" * 40
    tag = f"v{version}"
    setup_name = "dev.lanzhijiang.xenix-win-x64-stable-Setup.exe"
    full_name = f"dev.lanzhijiang.xenix-{version}-win-x64-stable-full.nupkg"
    ocr_name = f"xenix-knowledge-ocr-win-x64-test-runtime-{publish_release.digest(b'native ocr')}.zip"
    payloads = {
        setup_name: b"new setup",
        full_name: b"new full package",
        ocr_name: b"native ocr",
        "assets.win-x64-stable.json": json.dumps(
            [
                {"RelativeFileName": setup_name, "Type": "Installer"},
                {"RelativeFileName": full_name, "Type": "Full"},
                {"RelativeFileName": "deleted-Portable.zip", "Type": "Portable"},
            ],
            separators=(",", ":"),
        ).encode(),
        "releases.win-x64-stable.json": json.dumps(
            {
                "Assets": [
                    {
                        "Version": version,
                        "FileName": full_name,
                    }
                ]
            },
            separators=(",", ":"),
        ).encode(),
        "RELEASES-win-x64-stable": b"release-index",
    }
    artifacts = []
    for name, data in payloads.items():
        if name == ocr_name:
            artifact_type = "knowledge_ocr_runtime"
            relative = f"knowledge-ocr/{name}"
        elif name in publish_release.FEED_NAMES:
            artifact_type = "update_feed"
            relative = f"velopack/{name}"
        else:
            artifact_type = "desktop_release"
            relative = f"velopack/{name}"
        path = tmp_path / "dist" / Path(*relative.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        artifacts.append(
            {
                "type": artifact_type,
                "path": relative,
                "name": name,
                "bytes": len(data),
                "sha256": publish_release.digest(data),
            }
        )
    manifest = {
        "schema_version": 3,
        "version": version,
        "commit": commit,
        "release": {
            "protocol_version": 1,
            "tag": tag,
            "promotion_pr": 42,
        },
        "workflow": {
            "repository": "xiaoland/Xenix",
            "run_id": 100,
            "run_attempt": 2,
        },
        "unsigned": True,
        "packaged_smoke": "passed",
        "toolchain": {"python": "3.14.2"},
        "release_toml_sha256": "b" * 64,
        "lock_sha256": "c" * 64,
        "artifacts": artifacts,
    }
    manifest_path = tmp_path / "dist" / "release-manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    plan = publish_release.build_plan(
        tmp_path,
        manifest_path=manifest_path,
        expected_tag=tag,
        expected_commit=commit,
        expected_promotion_pr=42,
        expected_repository="xiaoland/Xenix",
    )
    return plan, payloads


class FakeReleaseStore:
    def __init__(self, objects: dict[str, bytes] | None = None) -> None:
        self.objects = dict(objects or {})
        self.mutations: list[tuple[str, str]] = []

    def exists(self, key: str) -> bool:
        return key in self.objects

    def read(self, key: str) -> bytes:
        return self.objects[key]

    def delete(self, key: str) -> None:
        del self.objects[key]
        self.mutations.append(("delete", key))

    def put_bytes_immutable(self, key: str, data: bytes) -> None:
        if key in self.objects and self.objects[key] != data:
            raise RuntimeError(f"Conflicting immutable release object: {key}")
        self.objects[key] = data
        self.mutations.append(("immutable-bytes", key))

    def upload_file(
        self,
        key: str,
        path: Path,
        *,
        immutable: bool,
        cache_control: str | None = None,
    ) -> None:
        data = path.read_bytes()
        if immutable and key in self.objects and self.objects[key] != data:
            raise RuntimeError(f"Conflicting immutable release object: {key}")
        self.objects[key] = data
        self.mutations.append(("immutable-file" if immutable else "mutable-file", key))

    def copy(
        self,
        source: str,
        destination: str,
        *,
        immutable: bool,
        cache_control: str | None = None,
    ) -> None:
        if (
            immutable
            and destination in self.objects
            and self.objects[destination] != self.objects[source]
        ):
            raise RuntimeError(f"Conflicting immutable release object: {destination}")
        self.objects[destination] = self.objects[source]
        self.mutations.append(("snapshot" if immutable else "mutable-copy", destination))

    def put_bytes_mutable(self, key: str, data: bytes) -> None:
        self.objects[key] = data
        self.mutations.append(("mutable-bytes", key))

    def verify_public(self, key: str, expected_sha256: str) -> None:
        assert publish_release.digest(self.objects[key]) == expected_sha256

    def require_no_cache(self, key: str) -> None:
        assert key in self.objects


def test_direct_release_updates_setup_and_publishes_canonical_feed_last(
    tmp_path: Path,
) -> None:
    plan, payloads = _release_fixture(tmp_path)
    old_canonical = json.dumps(
        {"Assets": [{"Version": "1.1.0", "FileName": "old.nupkg"}]}
    ).encode()
    store = FakeReleaseStore(
        {
            "published/re417": b"unrelated",
            f"published/{plan.setup['name']}": b"old generated setup",
            "published/Xenix-Setup.exe": b"old alias",
            "published/releases.win-x64-stable.json": old_canonical,
            "published/assets.win-x64-stable.json": b"old assets",
            "published/RELEASES-win-x64-stable": b"old index",
        }
    )

    result = publish_release.publish_release(plan, store)

    assert store.objects[f"published/{plan.setup['name']}"] == payloads[plan.setup["name"]]
    assert store.objects["published/Xenix-Setup.exe"] == payloads[plan.setup["name"]]
    for item in plan.immutable:
        assert store.objects[f"published/{item['name']}"] == payloads[item["name"]]
    feed_writes = [
        key
        for operation, key in store.mutations
        if operation == "mutable-bytes"
    ]
    assert feed_writes[-1] == "published/releases.win-x64-stable.json"
    assert any(
        key.startswith(result.history_prefix)
        for _, key in store.mutations
    )


def test_interrupted_same_tag_release_converges(tmp_path: Path) -> None:
    plan, payloads = _release_fixture(tmp_path)
    full = next(item for item in plan.immutable if item["name"].endswith(".nupkg"))
    store = FakeReleaseStore(
        {
            f"published/{full['name']}": payloads[full["name"]],
            f"published/{plan.setup['name']}": payloads[plan.setup["name"]],
            "published/releases.win-x64-stable.json": json.dumps(
                {"Assets": [{"Version": "1.1.0"}]}
            ).encode(),
        }
    )

    publish_release.publish_release(plan, store)

    assert publish_release.current_release_version(
        store.objects["published/releases.win-x64-stable.json"]
    ) == "1.2.0"


def test_release_version_regression_is_rejected_before_mutation(tmp_path: Path) -> None:
    plan, _ = _release_fixture(tmp_path, version="1.2.0")
    store = FakeReleaseStore(
        {
            "published/releases.win-x64-stable.json": json.dumps(
                {"Assets": [{"Version": "1.3.0"}]}
            ).encode()
        }
    )

    with pytest.raises(RuntimeError, match="regression"):
        publish_release.publish_release(plan, store)

    assert store.mutations == []


def test_failed_tag_cleanup_removes_only_its_own_packages_and_manifest(tmp_path: Path) -> None:
    live, _ = _release_fixture(tmp_path / "live", version="1.1.0")
    failed, payloads = _release_fixture(tmp_path / "failed", version="1.2.0")
    store = FakeReleaseStore()
    publish_release.publish_release(live, store)
    live_full = next(item for item in live.immutable if item["name"].endswith(".nupkg"))
    failed_full = next(item for item in failed.immutable if item["name"].endswith(".nupkg"))
    # A manifest may list shared or previously generated files from the output directory.
    shared = {**failed_full, "name": "shared.zip", "path": "velopack/shared.zip"}
    store.objects["published/shared.zip"] = payloads[failed_full["name"]]
    preserved = store.objects.copy()
    for item in failed.immutable:
        store.objects[f"published/{item['name']}"] = payloads[item["name"]]
    failed.manifest["artifacts"].extend([live_full, shared])
    manifest_key = f"published/release-manifests/{failed.tag}.json"
    store.objects[manifest_key] = json.dumps(failed.manifest).encode()

    publish_release.cleanup_orphans(failed.tag, store)
    publish_release.cleanup_orphans(failed.tag, store)

    assert store.objects == preserved
    assert [key for operation, key in store.mutations if operation == "delete"] == [
        f"published/{failed_full['name']}", manifest_key
    ]


def test_cleanup_refuses_live_tag_before_any_mutation(tmp_path: Path) -> None:
    plan, _ = _release_fixture(tmp_path)
    store = FakeReleaseStore()
    publish_release.publish_release(plan, store)
    before = store.objects.copy()

    with pytest.raises(RuntimeError, match="canonical release"):
        publish_release.cleanup_orphans(plan.tag, store)

    assert store.objects == before
