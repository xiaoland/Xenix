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
write_manifest = _load_script("write_release_manifest")


def _release_fixture(tmp_path: Path, *, version: str = "1.2.0", edition: str = "self-hosted"):
    commit = "a" * 40
    tag = f"v{version}"
    setup_name = "dev.lanzhijiang.xenix-win-x64-stable-Setup.exe"
    full_name = f"dev.lanzhijiang.xenix-{version}-win-x64-stable-full.nupkg"
    ocr_name = f"xenix-knowledge-ocr-win-x64-test-runtime-{publish_release.digest(b'native ocr')}.zip"
    vector_name = f"xenix-vector-{publish_release.digest(b'vector runtime')}.zip"
    payloads = {
        setup_name: b"new setup",
        full_name: b"new full package",
        ocr_name: b"native ocr",
        vector_name: b"vector runtime",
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
    dist = tmp_path / "dist"
    if edition == "consumer":
        def as_consumer(value: str) -> str:
            return value.replace("dev.lanzhijiang.xenix-", "dev.lanzhijiang.xenix.consumer-").replace(
                "win-x64-stable", "win-x64-consumer-stable",
            )
        payloads = {as_consumer(k): as_consumer(v.decode()).encode() for k, v in payloads.items()}
    executable = "xenix-consumer" if edition == "consumer" else "xenix"
    embedded = dist / executable / "_internal" / "xenix" / "resources"
    embedded.mkdir(parents=True)
    components = {ocr_name: "knowledge-ocr", vector_name: "knowledge-vector"}
    for name, data in payloads.items():
        path = dist / components.get(name, "velopack") / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if name not in components:
            continue
        catalog = {
            "schema_version": 1,
            "artifact_name": name,
            "artifact_bytes": len(data),
            "artifact_sha256": publish_release.digest(data),
        }
        if name == ocr_name:
            catalog.update(protocol_version=1, runtime_id="test-runtime", model_pack_id="test-pack")
            (path.parent / "runtime_catalog.json").write_text(json.dumps(catalog), encoding="utf-8")
        else:
            catalog["files"] = {
                f"{package}/__init__.py": publish_release.digest(b"test")
                for package in ("pyarrow", "lancedb")
            }
            for directory in (path.parent, embedded):
                (directory / "vector_catalog.json").write_text(json.dumps(catalog), encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(f'[project]\nversion = "{version}"\n', encoding="utf-8")
    (tmp_path / "release.toml").write_text(
        '[release]\nprotocol_version = 1\n[toolchain]\npython = "3.14.2"\n', encoding="utf-8"
    )
    (tmp_path / "pdm.lock").write_bytes(b"lock")
    with pytest.MonkeyPatch.context() as env:
        env.setenv("XENIX_PUBLIC_RELEASE_BUILD", "1")
        env.setenv("XENIX_BUILD_COMMIT", commit)
        env.setenv("XENIX_RELEASE_TAG", tag)
        env.setenv("XENIX_PROMOTION_PR", "42")
        env.setenv("GITHUB_REPOSITORY", "xiaoland/Xenix")
        env.setenv("GITHUB_RUN_ID", "100")
        env.setenv("GITHUB_RUN_ATTEMPT", "2")
        manifest_path = write_manifest.write_manifest(tmp_path, commit, edition)
    plan = publish_release.build_plan(
        tmp_path,
        manifest_path=manifest_path,
        expected_tag=tag,
        expected_commit=commit,
        expected_promotion_pr=42,
        expected_repository="xiaoland/Xenix",
        edition=edition,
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


@pytest.mark.parametrize("failure", ["catalog", "archive", "name"])
def test_manifest_rejects_mismatched_vector_runtime(tmp_path: Path, failure: str) -> None:
    _release_fixture(tmp_path)
    dist = tmp_path / "dist"
    base = dist / "knowledge-vector"
    archive = next(base.glob("*.zip"))
    embedded = dist / "xenix" / "_internal" / "xenix" / "resources" / "vector_catalog.json"
    if failure == "catalog":
        embedded.write_text("{}", encoding="utf-8")
    elif failure == "archive":
        archive.write_bytes(b"altered bytes!")
    else:
        catalog = json.loads(embedded.read_text(encoding="utf-8"))
        catalog["artifact_name"] = "unpinned.zip"
        archive.rename(base / "unpinned.zip")
        for path in (embedded, base / "vector_catalog.json"):
            path.write_text(json.dumps(catalog), encoding="utf-8")

    with pytest.raises(RuntimeError, match="vector"):
        write_manifest.collect_artifacts(dist)


def test_setup_size_is_advisory_but_manifest_must_match_local_file(tmp_path: Path) -> None:
    plan, _ = _release_fixture(tmp_path)
    plan.setup["bytes"] = 333_526_897
    plan.manifest_path.write_text(json.dumps(plan.manifest), encoding="utf-8")
    larger = publish_release.build_plan(
        tmp_path,
        manifest_path=plan.manifest_path,
        expected_tag=plan.tag,
        expected_commit=plan.manifest["commit"],
        expected_promotion_pr=42,
        expected_repository="xiaoland/Xenix",
    )
    assert larger.setup["bytes"] == 333_526_897
    with pytest.raises(RuntimeError, match="artifact verification failed.*Setup"):
        publish_release.verify_local_artifacts(larger)


@pytest.mark.parametrize("failure", ["missing", "name", "path", "legacy"])
def test_reject_invalid_publication_before_upload(tmp_path: Path, failure: str) -> None:
    plan, _ = _release_fixture(tmp_path)
    vector = next(item for item in plan.immutable if item["type"] == "knowledge_vector_runtime")
    if failure in {"missing", "legacy"}:
        plan.manifest["artifacts"].remove(vector)
        if failure == "legacy":
            plan.manifest["schema_version"] = 3
    elif failure == "name":
        vector.update(name="unversioned.zip", path="knowledge-vector/unversioned.zip")
    elif failure == "path":
        vector["path"] = f"velopack/{vector['name']}"
    plan.manifest_path.write_text(json.dumps(plan.manifest), encoding="utf-8")
    with pytest.raises(RuntimeError, match="vector|Setup|schema"):
        publish_release.build_plan(
            tmp_path,
            manifest_path=plan.manifest_path,
            expected_tag=plan.tag,
            expected_commit=plan.manifest["commit"],
            expected_promotion_pr=42,
            expected_repository="xiaoland/Xenix",
        )


def test_vector_public_verification_failure_leaves_previous_setup_and_feeds(tmp_path: Path) -> None:
    plan, payloads = _release_fixture(tmp_path)
    vector = next(item for item in plan.immutable if item["type"] == "knowledge_vector_runtime")
    key = f"published/{vector['name']}"

    class InterruptedStore(FakeReleaseStore):
        fail = True

        def verify_public(self, target: str, expected_sha256: str) -> None:
            if self.fail and target == key:
                raise RuntimeError("Vector download failed")
            super().verify_public(target, expected_sha256)

    store = InterruptedStore({"published/Xenix-Setup.exe": b"old setup"})
    with pytest.raises(RuntimeError, match="Vector download failed"):
        publish_release.publish_release(plan, store)

    assert store.objects[key] == payloads[vector["name"]]
    assert store.objects["published/Xenix-Setup.exe"] == b"old setup"
    assert all(operation == "immutable-file" for operation, _ in store.mutations)
    store.fail = False
    publish_release.publish_release(plan, store)
    assert store.objects["published/Xenix-Setup.exe"] == payloads[plan.setup["name"]]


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


@pytest.mark.parametrize("legacy", [False, True])
def test_failed_tag_cleanup_removes_only_its_own_packages_and_manifest(tmp_path: Path, legacy: bool) -> None:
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
    if legacy:
        failed.manifest["schema_version"] = 3
        failed.manifest["artifacts"] = [
            item for item in failed.manifest["artifacts"] if item["type"] != "knowledge_vector_runtime"
        ]
        failed.setup["bytes"] = 526_450_108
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


def test_consumer_release_never_replaces_self_hosted_downloads(tmp_path: Path) -> None:
    hosted, _ = _release_fixture(tmp_path / "hosted")
    consumer, payloads = _release_fixture(tmp_path / "consumer", edition="consumer")
    store = FakeReleaseStore()
    publish_release.publish_release(hosted, store)
    before = store.objects.copy()
    store.mutations.clear()
    publish_release.publish_release(consumer, store)
    assert all(key.startswith("published/consumer/") for _, key in store.mutations)
    assert all(store.objects[k] == v for k, v in before.items())
    assert store.objects["published/consumer/Xenix-Setup.exe"] == payloads[consumer.setup["name"]]
    assert store.mutations[-1][1] == "published/consumer/releases.win-x64-consumer-stable.json"
    with pytest.raises(RuntimeError, match="edition"):
        publish_release.build_plan(
            consumer.root, manifest_path=consumer.manifest_path, expected_tag=consumer.tag,
            expected_commit=consumer.manifest["commit"], expected_promotion_pr=42,
            expected_repository="xiaoland/Xenix", edition="self-hosted",
        )


def test_upload_reuses_checkpoint_after_disconnect(tmp_path, monkeypatch):
    from scripts import oss_release_store as transport

    installer = tmp_path / "installer"
    installer.write_bytes(b"installer")
    store = transport.OssReleaseStore(object(), public_origin="https://example.org", checkpoint_root=tmp_path)
    checkpoints = []

    def upload(*args, **kwargs):
        checkpoints.append(kwargs["store"])
        if len(checkpoints) == 1:
            raise transport.oss2.exceptions.RequestError(ConnectionResetError())

    monkeypatch.setattr(transport.time, "sleep", lambda _: None)
    monkeypatch.setattr(transport.oss2, "resumable_upload", upload)
    store.upload_file("published/installer", installer, immutable=False)
    assert checkpoints == [store.checkpoint_store, store.checkpoint_store]
