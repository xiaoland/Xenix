"""Validate a frozen Xenix app and create a drag-to-install macOS disk image."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


def notarize(submission: Path, target: Path) -> None:
    credentials = ["--keychain-profile", os.environ["XENIX_NOTARY_PROFILE"]]
    if keychain := os.environ.get("XENIX_NOTARY_KEYCHAIN"):
        credentials.extend(["--keychain", keychain])
    response = subprocess.check_output([
        "xcrun", "notarytool", "submit", submission, *credentials, "--wait", "--timeout", "45m", "--output-format", "json",
    ])
    result = json.loads(response)
    if result["status"] != "Accepted":
        raise RuntimeError(f"Notarization {result['id']} failed: {result['status']}")
    subprocess.run(["xcrun", "stapler", "staple", target], check=True)
    subprocess.run(["xcrun", "stapler", "validate", target], check=True)


def verify_deployment_target(app: Path, arch: str, minimum: str) -> None:
    """Check the shipped architecture, including universal frameworks such as Sparkle."""
    from macholib.mach_o import CPU_TYPE_NAMES, LC_BUILD_VERSION, LC_VERSION_MIN_MACOSX
    from macholib.MachO import MachO
    from macholib.util import iter_platform_files

    major, minor = map(int, minimum.split("."))
    target = (major << 16) | (minor << 8)
    for filename in iter_platform_files(app):
        for header in MachO(filename).headers:
            if CPU_TYPE_NAMES[header.header.cputype].lower() != arch:
                continue
            for command, data, _ in header.commands:
                if command.cmd == LC_BUILD_VERSION:
                    required = data.minos
                elif command.cmd == LC_VERSION_MIN_MACOSX:
                    required = data.version
                else:
                    continue
                if required > target:
                    version = f"{required >> 16}.{required >> 8 & 255}.{required & 255}"
                    raise ValueError(f"{filename} requires macOS {version}, above declared {minimum}")
                break
            break
        else:
            raise ValueError(f"Missing {arch} slice in {filename}")


def build_image(app: Path) -> Path:
    public = os.environ.get("XENIX_PUBLIC_RELEASE_BUILD", "").strip() == "1"
    if public and (not os.environ.get("XENIX_MAC_SIGN_IDENTITY", "").startswith("Developer ID Application: ")
                   or not os.environ.get("XENIX_NOTARY_PROFILE")):
        raise ValueError("A public DMG requires Developer ID signing and Apple notarization")
    contents = app / "Contents"
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    executable = contents / "MacOS" / info["CFBundleExecutable"]
    arch = subprocess.check_output(["lipo", "-archs", executable], text=True).strip()
    if arch not in ("arm64", "x86_64"):
        raise ValueError(f"Expected a native Apple silicon or Intel build, got {arch}")
    verify_deployment_target(app, arch, info["LSMinimumSystemVersion"])
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
    subprocess.run(
        [
            sys.executable, Path(__file__).with_name("verify_packaged_smoke.py"),
            "--executable", executable, "--verify-offline-reuse", "--timeout-seconds", "420",
        ],
        check=True,
    )
    version = info["CFBundleShortVersionString"]
    output = app.parent / f"{executable.name}-{version}-macos-{arch}.dmg"
    with TemporaryDirectory(dir=app.parent) as temporary:
        if public:
            if not info.get("SURequireSignedFeed") or not info.get("SUPublicEDKey"):
                raise ValueError("Missing signed Sparkle feed configuration")
            archive = Path(temporary) / "app.zip"
            subprocess.run(["ditto", "-c", "-k", "--keepParent", app, archive], check=True)
            notarize(archive, app)
            subprocess.run(["spctl", "--assess", "--type", "execute", app], check=True)
        stage = Path(temporary) / "volume"
        stage.mkdir()
        subprocess.run(["ditto", "--noextattr", "--noqtn", app, stage / app.name], check=True)
        if public:
            subprocess.run(["xcrun", "stapler", "validate", stage / app.name], check=True)
        else:
            guide = Path(__file__).resolve().parents[1] / "website/public/images/xenix/macos-first-open.png"
            shutil.copyfile(guide, stage / "打不开？看这里.png")
        (stage / "Applications").symlink_to("/Applications", target_is_directory=True)
        image = Path(temporary) / output.name
        subprocess.run(
            ["hdiutil", "create", "-volname", app.stem, "-srcfolder", stage, "-format", "UDZO", "-fs", "HFS+", image],
            check=True,
        )
        if identity := os.environ.get("XENIX_MAC_SIGN_IDENTITY"):
            subprocess.run(["codesign", "--sign", identity, "--timestamp", image], check=True)
        if public:
            notarize(image, image)
            subprocess.run(["spctl", "--assess", "--type", "open", "--context", "context:primary-signature", image], check=True)
        subprocess.run(["hdiutil", "verify", image], check=True)
        image.replace(output)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path, help="Path to the output .app from package_app.py.")
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("Disk images must be built on macOS.")
    print(build_image(args.app.resolve()))
