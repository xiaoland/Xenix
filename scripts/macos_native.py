"""Build native macOS helpers with the architecture of the packaging interpreter."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
MINIMUM_MACOS = {"arm64": "14.0", "x86_64": "15.0"}
SPARKLE_URL = "https://github.com/sparkle-project/Sparkle/releases/download/2.11.0/Sparkle-2.11.0.tar.xz"
SPARKLE_SHA256 = "34940e60a4f8a0b1c3bcbb8a6ecc15a0708b55d0b667e9a3bfc732df354bb89e"


def stage_arm64_bindings(binaries: list[tuple[str, str, str]], stage: Path) -> None:
    """Retarget only the audited PySide bindings before PyInstaller signs them."""
    from importlib.metadata import version

    # Qt itself targets 13. The 6.11.1 universal wheels stamp the Python
    # bindings with 15 even though their system imports are available on 14.
    for package in ("PySide6-Essentials", "PySide6-Addons", "shiboken6"):
        if version(package) != "6.11.1":
            raise RuntimeError(f"Recheck macOS deployment target and system imports for {package}")
    for index, (name, source, kind) in enumerate(binaries):
        path = Path(name)
        if path.parent.name not in {"PySide6", "shiboken6"} or ".abi3." not in path.name:
            continue
        output = stage / path
        output.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([
            "xcrun", "vtool", "-arch", "arm64", "-set-build-version", "macos", MINIMUM_MACOS["arm64"],
            "15.0", "-replace", "-output", output, source,
        ], check=True)
        binaries[index] = (name, str(output), kind)


def compile_helper(source: str, output: Path, *flags: str) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        "xcrun", "clang", "-arch", platform.machine(), f"-mmacosx-version-min={MINIMUM_MACOS[platform.machine()]}",
        "-O2", "-fobjc-arc", "-Wall", "-Werror", ROOT / "native/macos" / source,
        "-framework", "Foundation", *flags, "-o", output,
    ], check=True)


def build_vision() -> None:
    compile_helper("vision.m", Path(sys.prefix) / "share/xenix/xenix-vision",
                   "-framework", "Vision", "-framework", "ImageIO", "-framework", "CoreGraphics")


def sparkle_distribution() -> Path:
    cache = ROOT / "build" / "macos" / SPARKLE_SHA256
    cache.mkdir(parents=True, exist_ok=True)
    archive = cache / "Sparkle.tar.xz"
    with TemporaryDirectory(dir=cache) as tmp:
        if not archive.exists():
            download = Path(tmp) / archive.name
            with urllib.request.urlopen(SPARKLE_URL, timeout=120) as response, download.open("wb") as output:
                shutil.copyfileobj(response, output)
            if hashlib.sha256(download.read_bytes()).hexdigest() != SPARKLE_SHA256:
                raise ValueError("Sparkle download checksum mismatch")
            download.replace(archive)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != SPARKLE_SHA256:
            raise ValueError("Sparkle archive checksum mismatch")
        with tarfile.open(archive) as tar:
            tar.extractall(tmp, filter="data")
        distribution = cache / platform.machine()
        if distribution.exists():
            shutil.rmtree(distribution)
        Path(tmp).rename(distribution)
    return distribution


def install_sparkle(app: Path, settings: dict[str, object]) -> None:
    import plistlib

    distribution = sparkle_distribution()
    contents = app / "Contents"
    frameworks = contents / "Frameworks"
    framework = frameworks / "Sparkle.framework"
    bridge = frameworks / "libxenix-updates.dylib"
    compile_helper("updates.m", bridge, "-dynamiclib", "-F", str(distribution), "-framework", "Sparkle",
                   "-framework", "AppKit", "-Wl,-rpath,@loader_path", "-Wl,-install_name,@rpath/libxenix-updates.dylib")
    shutil.copytree(distribution / framework.name, framework, symlinks=True)
    binaries = framework / "Versions/B"
    # Xenix isn't sandboxed. Sparkle runs its installer directly.
    (framework / "XPCServices").unlink()
    shutil.rmtree(binaries / "XPCServices")
    shutil.copyfile(distribution / "LICENSE", contents / "Resources" / "Sparkle-LICENSE.txt")
    plist = contents / "Info.plist"
    plist.write_bytes(plistlib.dumps(plistlib.loads(plist.read_bytes()) | settings))
    identity = os.environ.get("XENIX_MAC_SIGN_IDENTITY") or "-"
    flags = ["--options", "runtime", "--timestamp"] if identity != "-" else []
    for target in (binaries / "Autoupdate", binaries / "Updater.app", framework, bridge, app):
        # The hardened runtime denies the microphone unless the app itself declares it.
        entitlements = ["--entitlements", ROOT / "native/macos/entitlements.plist"] if target == app and flags else []
        subprocess.run(["codesign", "--force", "--sign", identity, *flags, *entitlements, target], check=True)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)


if __name__ == "__main__":
    build_vision()
