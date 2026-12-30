"""Publish a consumer preview without changing the stable installer or update feed."""
import hashlib
import json
import os
from pathlib import Path
import platform
import sys
import tempfile
import tomllib
from xml.etree import ElementTree as ET

import oss2

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "infra/consumer/ops"), str(ROOT / "scripts")]


def publish_components(store, prefix):
    for catalog in (
        ROOT / "dist/candidate/knowledge-vector/vector_catalog.json",
        ROOT / "dist/knowledge-ocr/runtime_catalog.json",
    ):
        item = json.loads(catalog.read_text(encoding="utf-8"))
        archive = catalog.parent / item["artifact_name"]
        if archive.parent != catalog.parent or not archive.name.endswith(f"-{item['artifact_sha256']}.zip"):
            raise ValueError("Invalid runtime catalog")
        key = f"{prefix}/{archive.name}"
        # The same content-addressed component can be used by older installations.
        store.upload_file(key, archive, immutable=True, cache_control="public,max-age=31536000,immutable")
        store.verify_public(key, item["artifact_sha256"])
        print(f"Verified {key} sha256={item['artifact_sha256']}")


def publish_update(store, key, payload, digest, feed_key, feed):
    store.upload_file(key, payload, immutable=True, cache_control="public,max-age=31536000,immutable")
    store.verify_public(key, digest)
    store.put_bytes_mutable(feed_key, feed)
    store.verify_public(feed_key, hashlib.sha256(feed).hexdigest())
    store.require_no_cache(feed_key)
    print(f"Verified {feed_key} -> {key} sha256={digest}")


def windows_updates(store, prefix, directory):
    channel = os.environ["XENIX_UPDATE_CHANNEL"]
    version = os.environ["XENIX_PREVIEW_VERSION"]
    feed = (directory / f"releases.{channel}.json").read_bytes()
    feed_key = f"{prefix}/releases.{channel}.json"
    asset, = json.loads(feed)["Assets"]
    if asset["Type"] != "Full" or asset["Version"] != version:
        raise ValueError("Expected a full Velopack package for this version")
    if store.exists(feed_key):
        current = json.loads(store.read(feed_key))["Assets"][0]["Version"]
        if preview_number(current) >= preview_number(version):
            raise ValueError(f"Already published {current}")
    path = directory / asset["FileName"]
    publish_components(store, prefix)
    publish_update(store, f"{prefix}/{path.name}", path, asset["SHA256"].lower(), feed_key, feed)


def preview_number(version):
    return tuple(map(int, version.split("-preview.")[1].split(".")))


def mac_updates(store, prefix, image, arch, tmp):
    from scripts.macos_native import sparkle_distribution
    from scripts.macos_release import sparkle_settings
    from scripts.publish_macos import SPARKLE, signed_download, verify_feed, verify_image, version_tuple

    release = tomllib.loads((ROOT / "release.toml").read_text())
    app = release["application"] | release["editions"]["consumer"]
    key = os.environ.pop("XENIX_SPARKLE_PRIVATE_KEY")
    version, build = os.environ["XENIX_PREVIEW_VERSION"], os.environ["XENIX_MAC_BUILD_NUMBER"]
    settings = sparkle_settings(os.environ, "consumer", arch, os.environ["XENIX_CONSUMER_API_URL"])
    verify_image(image, arch, version, app, settings, build=build)
    tool = sparkle_distribution() / "bin/sign_update"
    download = signed_download(image, edition="consumer", arch=arch, origin=os.environ["RELEASES_OSS_PUBLIC_URL"],
                               version=version, build=build, application=app, tool=tool, private_key=key,
                               public_key=os.environ["XENIX_SPARKLE_PUBLIC_KEY"], preview=True)
    folder = f"{prefix}/{download.prefix.removeprefix('published/')}"
    feed_key = f"{folder}/appcast.xml"
    if store.exists(feed_key):
        xml = tmp / "appcast.xml"
        xml.write_bytes(store.read(feed_key))
        verify_feed(tool, key, xml)
        current = ET.parse(xml).findtext(f"channel/item/{SPARKLE}version")
        if version_tuple(current) >= version_tuple(build):
            raise ValueError(f"Already published Mac build {current}")
    key = f"{folder}/{image.name}"
    publish_update(store, key, image, download.sha256, feed_key, download.feed)
    return key, download.sha256


def publish():
    from scripts.oss_release_store import OssReleaseStore
    from target import target

    cfg = target["previewDownloads"]
    if sys.platform == "win32":
        variant, pattern = "windows", "candidate/*-Setup.exe"
    else:
        arch = platform.machine()
        variant, pattern = f"macos-{arch}", f"macos-{arch}/*.dmg"
    installer, = (ROOT / "dist").glob(pattern)
    prefix = f"published/{cfg['prefix']}"
    key = f"{prefix}/{cfg['files'][variant]}"
    endpoint = f"oss-{cfg['region']}.aliyuncs.com"
    auth = oss2.StsAuth(os.environ["ALIBABA_CLOUD_ACCESS_KEY_ID"],
                        os.environ["ALIBABA_CLOUD_ACCESS_KEY_SECRET"],
                        os.environ["ALIBABA_CLOUD_SECURITY_TOKEN"])
    with tempfile.TemporaryDirectory() as tmp:
        store = OssReleaseStore(
            oss2.Bucket(auth, f"https://{endpoint}", cfg["bucket"]),
            public_origin=f"https://{cfg['bucket']}.{endpoint}/published",
            checkpoint_root=Path(tmp),
        )
        if variant == "windows":
            windows_updates(store, prefix, installer.parent)
            with installer.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
            store.upload_file(key, installer, immutable=False, cache_control="no-cache")
        else:
            source_key, digest = mac_updates(store, prefix, installer, arch, Path(tmp))
            store.copy(source_key, key, immutable=False, cache_control="no-cache")
        store.verify_public(key, digest)
        store.require_no_cache(key)
        print(f"Verified {key} sha256={digest}")


if __name__ == "__main__":
    try:
        publish()
    except oss2.exceptions.OssError as error:
        raise SystemExit(f"OSS {error.status} {error.code} ({error.request_id})") from None
