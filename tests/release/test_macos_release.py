from __future__ import annotations

import base64
import hashlib
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.macos_release import ARCHITECTURES, EDITIONS, channel, sparkle_settings
from scripts.publish_macos import Download, publish

PUBLIC_KEY = base64.b64encode(bytes(range(32))).decode()
ENV = {
    "XENIX_PUBLIC_RELEASE_BUILD": "1",
    "XENIX_MAC_SIGN_IDENTITY": "Developer ID Application: Example (ABCDEF1234)",
    "XENIX_SPARKLE_PUBLIC_KEY": PUBLIC_KEY,
    "RELEASES_OSS_PUBLIC_URL": "https://releases.example.invalid/",
}


def test_sparkle_channels_and_validation():
    assert sparkle_settings({}, "consumer", "arm64", "") == {}
    feeds = set()
    for edition in EDITIONS:
        for arch in ARCHITECTURES:
            settings = sparkle_settings(ENV, edition, arch, "https://api.example.invalid")
            assert settings["SURequireSignedFeed"] and settings["SUVerifyUpdateBeforeExtraction"]
            assert settings["SURequireFeedBundleIdentifier"]
            assert settings["SUFeedURL"] == f"https://releases.example.invalid/macos/{edition}/{arch}/appcast.xml"
            feeds.add(settings["SUFeedURL"])
    assert len(feeds) == 4
    for field in ("XENIX_MAC_SIGN_IDENTITY", "RELEASES_OSS_PUBLIC_URL", "XENIX_SPARKLE_PUBLIC_KEY"):
        with pytest.raises(ValueError):
            sparkle_settings(ENV | {field: ""}, "self-hosted", "arm64", "")
    with pytest.raises(ValueError):
        sparkle_settings(ENV, "consumer", "x86_64", "http://127.0.0.1:8788")
    with pytest.raises(ValueError):
        sparkle_settings(ENV, "consumer", "x86_64", "https://localhost")


def downloads() -> list[Download]:
    return [
        Download("published/" + channel(edition, arch), Path("1.6.4.dmg"), "checksum", b"feed")
        for edition in EDITIONS for arch in ARCHITECTURES
    ]


def test_missing_failed_or_older_release_does_not_change_live_pointers():
    store = Mock()
    store.exists.return_value = False
    with pytest.raises(ValueError):
        publish(store, downloads()[:-1], "1.6.4")
    store.exists.return_value = True
    store.read.return_value = (
        b'<rss xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle">'
        b'<channel><item><sparkle:version>1.10.1</sparkle:version></item></channel></rss>'
    )
    with pytest.raises(RuntimeError, match="downgrade"):
        publish(store, downloads(), "1.6.4")
    store.upload_file.assert_not_called()
    store.exists.return_value = False
    store.verify_public.side_effect = [None, None, None, RuntimeError("hash mismatch")]
    with pytest.raises(RuntimeError, match="hash mismatch"):
        publish(store, downloads(), "1.6.4")
    store.copy.assert_not_called()
    store.put_bytes_mutable.assert_not_called()


def test_self_hosted_can_ship_while_consumer_release_is_disabled():
    store = Mock()
    store.exists.return_value = False
    selected = [download for download in downloads() if "/self-hosted/" in download.prefix]
    publish(store, selected, "1.6.4", editions=("self-hosted",))
    assert store.upload_file.call_count == len(ARCHITECTURES)
    with pytest.raises(ValueError, match="Missing"):
        publish(store, selected[:-1], "1.6.4", editions=("self-hosted",))


def test_publication_verifies_all_images_aliases_and_appcasts():
    store = Mock()
    store.exists.return_value = False
    publish(store, downloads(), "1.6.4")
    assert store.verify_public.call_count == 12
    for download in downloads():
        store.copy.assert_any_call(download.key, download.prefix + "/Xenix.dmg", immutable=False, cache_control="no-cache")
        store.verify_public.assert_any_call(download.prefix + "/appcast.xml", hashlib.sha256(download.feed).hexdigest())


@pytest.mark.skipif(sys.platform != "darwin", reason="Requires Apple's vtool and universal PySide wheels")
def test_arm64_binding_deployment_target(tmp_path):
    import shiboken6

    from scripts.macos_native import stage_arm64_bindings
    from scripts.package_dmg import verify_deployment_target

    source = next(Path(shiboken6.__file__).parent.glob("Shiboken.abi3.so"))
    binaries = [("shiboken6/Shiboken.abi3.so", str(source), "EXTENSION")]
    stage_arm64_bindings(binaries, tmp_path)
    verify_deployment_target(tmp_path, "arm64", "14.0")
    with pytest.raises(ValueError, match="requires macOS 15"):
        verify_deployment_target(tmp_path, "x86_64", "14.0")
    verify_deployment_target(tmp_path, "x86_64", "15.0")


@pytest.mark.skipif(sys.platform != "darwin", reason="Apple notarization CLI")
def test_rejected_notarization_never_staples(tmp_path, monkeypatch):
    from scripts import package_dmg

    monkeypatch.setenv("XENIX_NOTARY_PROFILE", "fixture")
    monkeypatch.setattr(package_dmg.subprocess, "check_output", lambda cmd: b'{"status":"Invalid","id":"fixture"}')
    runner = Mock()
    monkeypatch.setattr(package_dmg.subprocess, "run", runner)
    with pytest.raises(RuntimeError, match="Invalid"):
        package_dmg.notarize(tmp_path / "sample.zip", tmp_path / "Xenix.app")
    runner.assert_not_called()


@pytest.mark.skipif(sys.platform != "darwin", reason="Sparkle tools run on macOS")
@pytest.mark.parametrize(("arch", "minimum"), [("arm64", "14.0"), ("x86_64", "15.0")])
def test_sparkle_signatures_with_disposable_key(tmp_path, arch, minimum):
    import os
    from xml.etree import ElementTree as ET

    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from scripts.macos_native import ROOT, SPARKLE_SHA256, sparkle_distribution
    from scripts.publish_macos import SPARKLE, signed_download

    if not (ROOT / "build/macos" / SPARKLE_SHA256 / "Sparkle.tar.xz").is_file() and not os.getenv("GITHUB_ACTIONS"):
        pytest.skip("Requires the pinned Sparkle archive from a local Mac build")
    tool = sparkle_distribution() / "bin/sign_update"
    key = Ed25519PrivateKey.generate()
    image = tmp_path / "test.dmg"
    image.write_bytes(b"test payload")
    options = {
        "edition": "consumer",
        "arch": arch,
        "origin": "https://fixture.invalid",
        "version": "1.6.4",
        "application": {"title": "Fixture", "pack_id": "dev.example.fixture"},
        "tool": tool,
        "private_key": base64.b64encode(key.private_bytes_raw()).decode(),
    }
    with pytest.raises(InvalidSignature):
        signed_download(image, public_key=PUBLIC_KEY, **options)
    signed = signed_download(
        image, public_key=base64.b64encode(key.public_key().public_bytes_raw()).decode(), **options,
    )
    feed = ET.fromstring(signed.feed)
    assert feed.findtext(f"channel/{SPARKLE}bundleIdentifier") == "dev.example.fixture"
    assert feed.findtext(f"channel/item/{SPARKLE}minimumSystemVersion") == minimum
    enclosure = feed.find("channel/item/enclosure")
    assert enclosure is not None
    assert enclosure.get("url") == f"https://fixture.invalid/macos/consumer/{arch}/test.dmg"
    signature = base64.b64decode(enclosure.attrib[SPARKLE + "edSignature"])
    with pytest.raises(InvalidSignature):
        key.public_key().verify(signature, b"tampered")


def test_preview_requires_explicit_api_and_sparkle_but_no_apple_identity():
    env = {
        "XENIX_MAC_PREVIEW_BUILD": "1",
        "XENIX_SPARKLE_PUBLIC_KEY": PUBLIC_KEY,
        "RELEASES_OSS_PUBLIC_URL": ENV["RELEASES_OSS_PUBLIC_URL"],
    }
    api = "https://api.example.invalid"
    for arch in ARCHITECTURES:
        settings = sparkle_settings(env, "consumer", arch, api)
        assert settings == sparkle_settings(ENV, "consumer", arch, api)
        assert settings["SUEnableAutomaticChecks"]
    for key in ("RELEASES_OSS_PUBLIC_URL", "XENIX_SPARKLE_PUBLIC_KEY"):
        with pytest.raises(ValueError):
            sparkle_settings(env | {key: ""}, "consumer", "arm64", api)
    with pytest.raises(ValueError):
        sparkle_settings(env, "consumer", "arm64", "http://127.0.0.1:8788")
    local = "http://127.0.0.1:8788"
    rehearsal = {"XENIX_LOCAL_API_PREVIEW": "1", "XENIX_CONSUMER_API_URL": local}
    assert sparkle_settings(env | rehearsal, "consumer", "arm64", local)["SUEnableAutomaticChecks"]
    with pytest.raises(ValueError):
        sparkle_settings(ENV | rehearsal, "consumer", "arm64", local)
    with pytest.raises(ValueError):
        sparkle_settings(env | rehearsal, "consumer", "arm64", "http://127.0.0.1:9000")
    with pytest.raises(ValueError):
        sparkle_settings(env, "self-hosted", "arm64", api)


def test_preview_only_promotes_two_consumer_feeds_and_cannot_replace_notarized_builds():
    store = Mock()
    store.exists.return_value = False
    consumer = [d for d in downloads() if "/consumer/" in d.prefix]
    for invalid in (consumer[:1], downloads(), downloads()[:2]):
        with pytest.raises(ValueError):
            publish(store, invalid, "1.6.5", preview=True)
    store.upload_file.assert_not_called()
    publish(store, consumer, "1.6.5", preview=True)
    assert store.verify_public.call_count == 6
    for download in consumer:
        store.put_bytes_mutable.assert_any_call(download.prefix + "/appcast.xml", download.feed)
    store.reset_mock()
    store.exists.return_value = True
    store.read.return_value = b"<rss><channel><item/></channel></rss>"
    with pytest.raises(RuntimeError, match="notarized"):
        publish(store, consumer, "1.6.6", preview=True)
    store.upload_file.assert_not_called()
