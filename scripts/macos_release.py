"""Shared macOS release identity, Sparkle configuration and publication."""
from __future__ import annotations

import base64
from collections.abc import Mapping

from scripts.release_urls import public_url, validate_consumer_api

EDITIONS = ("self-hosted", "consumer")
ARCHITECTURES = ("arm64", "x86_64")


def channel(edition: str, arch: str) -> str:
    if edition not in EDITIONS or arch not in ARCHITECTURES:
        raise ValueError("Unknown macOS distribution channel")
    return f"macos/{edition}/{arch}"


def sparkle_settings(env: Mapping[str, str], edition: str, arch: str, consumer_url: str) -> dict[str, object]:
    public = env.get("XENIX_PUBLIC_RELEASE_BUILD", "").strip() == "1"
    preview = env.get("XENIX_MAC_PREVIEW_BUILD") == "1"
    if preview and (public or edition != "consumer" or env.get("XENIX_MAC_SIGN_IDENTITY")):
        raise ValueError("Preview builds require the ad-hoc consumer configuration")
    if public or preview:
        if public and not env.get("XENIX_MAC_SIGN_IDENTITY", "").startswith("Developer ID Application: "):
            raise ValueError("Public macOS builds require a Developer ID Application identity")
        if edition == "consumer":
            validate_consumer_api(consumer_url, env if preview else {})
    key = env.get("XENIX_SPARKLE_PUBLIC_KEY", "").strip()
    if not key and not (public or preview):
        return {}
    if len(base64.b64decode(key, validate=True)) != 32:
        raise ValueError("Invalid Sparkle Ed25519 public key")
    origin = public_url(env.get("RELEASES_OSS_PUBLIC_URL", ""))
    return {
        "SUFeedURL": f"{origin}/{channel(edition, arch)}/appcast.xml",
        "SUPublicEDKey": key,
        "SUEnableAutomaticChecks": True,
        "SUVerifyUpdateBeforeExtraction": True,
        "SURequireSignedFeed": True,
        "SURequireFeedBundleIdentifier": True,
    }
