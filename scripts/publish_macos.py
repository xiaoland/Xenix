"""Promote verified Mac downloads and signed Sparkle feeds."""
from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import tomllib
from xml.etree import ElementTree as ET

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.macos_native import MINIMUM_MACOS, ROOT, sparkle_distribution
from scripts.macos_release import ARCHITECTURES, EDITIONS, channel, sparkle_settings
from scripts.oss_release_store import OssReleaseStore
from scripts.release_urls import public_url

NAMESPACE = "http://www.andymatuschak.org/xml-namespaces/sparkle"
ET.register_namespace("sparkle", NAMESPACE)
SPARKLE = f"{{{NAMESPACE}}}"


@dataclass(frozen=True)
class Download:
    prefix: str
    image: Path
    sha256: str
    feed: bytes

    @property
    def key(self) -> str:
        return f"{self.prefix}/{self.image.name}"


def version_tuple(version: str) -> tuple[int, ...]:
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Mac stable releases require a three-part numeric version")
    return tuple(int(part) for part in version.split("."))


def verify_image(
    image: Path, arch: str, version: str, application: dict[str, str], settings: dict[str, object],
    *, build: str | None = None,
) -> None:
    executable = Path(application["main_exe"]).stem
    subprocess.run(["hdiutil", "verify", image], check=True)
    with TemporaryDirectory() as tmp:
        mount = Path(tmp) / "mounted"
        mount.mkdir()
        subprocess.run(
            ["hdiutil", "attach", "-nobrowse", "-noautoopen", "-readonly", "-mountpoint", mount, image], check=True,
        )
        try:
            app = mount / f"{application['title']}.app"
            subprocess.run(["codesign", "--verify", "--strict", "--deep", app], check=True)
            contents = app / "Contents"
            info = plistlib.loads((contents / "Info.plist").read_bytes())
            actual = subprocess.check_output(["lipo", "-archs", contents / "MacOS" / executable], text=True).strip()
            if (actual != arch or info["CFBundleShortVersionString"] != version
                    or info["LSMinimumSystemVersion"] != MINIMUM_MACOS[arch]
                    or info["CFBundleIdentifier"] != application["pack_id"]
                    or info["CFBundleVersion"] != (build or version) or info["CFBundleExecutable"] != executable
                    or any(info.get(k) != value for k, value in settings.items())
                    or not (contents / "Frameworks/libxenix-updates.dylib").is_file()):
                raise ValueError(f"Unexpected Mac identity or update feed in {image.name}")
        finally:
            subprocess.run(["hdiutil", "detach", mount], check=True)


def verify_feed(tool: Path, private_key: str, xml: Path) -> None:
    subprocess.run(
        [tool, "--ed-key-file", "-", "--verify", xml], input=private_key.strip() + "\n", text=True, check=True,
    )


def signed_download(
    image: Path, *, edition: str, arch: str, origin: str, version: str, application: dict[str, str],
    tool: Path, private_key: str, public_key: str, preview: bool = False,
    build: str | None = None,
) -> Download:
    def sign(path: Path) -> str:
        return subprocess.check_output(
            [tool, "--ed-key-file", "-", "-p", path], input=private_key.strip() + "\n", text=True,
        ).strip()

    relative = channel(edition, arch)
    signature = sign(image)
    verifier = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key, validate=True))
    data = image.read_bytes()
    verifier.verify(base64.b64decode(signature, validate=True), data)
    digest = hashlib.sha256(data).hexdigest()
    del data
    rss = ET.Element("rss", version="2.0")
    feed = ET.SubElement(rss, "channel")
    ET.SubElement(feed, "title").text = application["title"]
    ET.SubElement(feed, SPARKLE + "bundleIdentifier").text = application["pack_id"]
    item = ET.SubElement(feed, "item")
    if preview:
        ET.SubElement(item, "category").text = "preview"
    ET.SubElement(item, "title").text = f"{application['title']} {version}"
    ET.SubElement(item, SPARKLE + "version").text = build or version
    ET.SubElement(item, SPARKLE + "shortVersionString").text = version
    ET.SubElement(item, SPARKLE + "minimumSystemVersion").text = MINIMUM_MACOS[arch]
    ET.SubElement(item, "enclosure", {
        "url": f"{origin}/{relative}/{image.name}", "length": str(image.stat().st_size),
        "type": "application/octet-stream", SPARKLE + "edSignature": signature,
    })
    with TemporaryDirectory() as tmp:
        xml = Path(tmp) / "appcast.xml"
        ET.ElementTree(rss).write(xml, encoding="utf-8", xml_declaration=True)
        sign(xml)
        verify_feed(tool, private_key, xml)
        return Download("published/" + relative, image, digest, xml.read_bytes())


def publish(
    store: OssReleaseStore, downloads: list[Download], version: str, *, preview: bool = False,
    editions: tuple[str, ...] = EDITIONS,
) -> None:
    if preview:
        editions = ("consumer",)
    expected = {"published/" + channel(e, a) for e in editions for a in ARCHITECTURES}
    if len(downloads) != len(expected) or {d.prefix for d in downloads} != expected:
        raise ValueError("Missing or unexpected macOS downloads")
    for download in downloads:
        key = f"{download.prefix}/appcast.xml"
        if store.exists(key):
            feed = ET.fromstring(store.read(key))
            if preview and feed.findtext("channel/item/category") != "preview":
                raise RuntimeError(f"Refusing to replace a notarized release with a preview: {key}")
            current = feed.findtext(f"channel/item/{SPARKLE}version")
            if not current or version_tuple(current) > version_tuple(version):
                raise RuntimeError(f"Refusing to downgrade {key}")
    # Keep all live pointers unchanged until every immutable download has been verified.
    for download in downloads:
        store.upload_file(download.key, download.image, immutable=True, cache_control="public, max-age=31536000, immutable")
        store.verify_public(download.key, download.sha256)
    for download in downloads:
        alias = f"{download.prefix}/Xenix.dmg"
        store.copy(download.key, alias, immutable=False, cache_control="no-cache")
        store.verify_public(alias, download.sha256)
        store.require_no_cache(alias)
    for download in downloads:
        key = f"{download.prefix}/appcast.xml"
        store.put_bytes_mutable(key, download.feed)
        store.verify_public(key, hashlib.sha256(download.feed).hexdigest())
        store.require_no_cache(key)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", action="store_true", help="Publish the two ad-hoc consumer builds")
    parser.add_argument("--editions", nargs="+", choices=EDITIONS, default=EDITIONS)
    args = parser.parse_args()
    preview = args.preview
    editions = ("consumer",) if preview else tuple(args.editions)
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    version_tuple(version)
    if os.environ["GITHUB_REF"] != f"refs/tags/v{version}":
        raise ValueError("Not the approved release tag")
    origin = public_url(os.environ["RELEASES_OSS_PUBLIC_URL"])
    release = tomllib.loads((ROOT / "release.toml").read_text())
    private_key = os.environ.pop("XENIX_SPARKLE_PRIVATE_KEY")
    public_key = os.environ["XENIX_SPARKLE_PUBLIC_KEY"].strip()
    tool = sparkle_distribution() / "bin/sign_update"
    downloads = []
    for edition in editions:
        application = release["application"] | release["editions"][edition]
        for arch in ARCHITECTURES:
            stem = Path(application["main_exe"]).stem
            image = ROOT / "dist/releases" / f"{stem}-{version}-macos-{arch}.dmg"
            settings = sparkle_settings(os.environ, edition, arch, "")
            verify_image(image, arch, version, application, settings)
            if not preview:
                subprocess.run(["codesign", "--verify", "--strict", image], check=True)
                subprocess.run(["xcrun", "stapler", "validate", image], check=True)
                subprocess.run([
                    "spctl", "--assess", "--type", "open", "--context", "context:primary-signature", image,
                ], check=True)
            downloads.append(signed_download(
                image, edition=edition, arch=arch, origin=origin, version=version, application=application,
                tool=tool, private_key=private_key, public_key=public_key, preview=preview,
            ))
    store = OssReleaseStore.from_environment(checkpoint_root=ROOT / "build/macos-upload")
    # A fresh key pair can sign the new builds but cannot reach existing clients.
    with TemporaryDirectory() as tmp:
        xml = Path(tmp) / "appcast.xml"
        for download in downloads:
            key = f"{download.prefix}/appcast.xml"
            if store.exists(key):
                xml.write_bytes(store.read(key))
                verify_feed(tool, private_key, xml)
    publish(store, downloads, version, preview=preview, editions=editions)
    if preview:
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
            print(f"消费版双架构预览包和更新源已验证。`XENIX_CONSUMER_MAC_PREVIEW_URL={origin}/macos/consumer`", file=summary)


if __name__ == "__main__":
    main()
