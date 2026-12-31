from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tomllib
from pathlib import Path


def prune_missing_assets(output: Path) -> None:
    artifact_names = {path.name for path in output.iterdir() if path.is_file()}
    for assets_path in output.glob("assets.*.json"):
        assets = json.loads(assets_path.read_text(encoding="utf-8"))
        retained = [
            asset
            for asset in assets
            if str(asset.get("RelativeFileName") or "") in artifact_names
        ]
        assets_path.write_text(
            json.dumps(retained, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )


def _resolve_build_epoch(project_root: Path) -> int:
    raw = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if raw.isdigit():
        return int(raw)
    result = subprocess.run(
        ["git", "show", "-s", "--format=%ct", "HEAD"],
        check=True,
        cwd=project_root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    value = result.stdout.strip()
    if not value.isdigit():
        raise RuntimeError(f"Resolved build timestamp is not a Unix epoch: {value!r}.")
    return int(value)


def _normalize_mtimes(directory: Path, epoch: int) -> None:
    for path in directory.rglob("*"):
        if path.is_file():
            os.utime(path, (epoch, epoch))


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the selected desktop edition installer.")
    parser.add_argument("--edition", choices=("self-hosted", "consumer"), default="self-hosted")
    parser.add_argument("--source", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    release = tomllib.loads((root / "release.toml").read_text(encoding="utf-8"))
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    app = release["application"] | release["editions"][args.edition]
    source = args.source or root / "dist" / Path(app["main_exe"]).stem
    if not (source / app["main_exe"]).is_file():
        raise RuntimeError("Run 'pdm run package' and 'pdm run smoke-package' first.")
    staging = root / "build" / f"velopack-staging-{args.edition}"
    output = args.output or root / "dist" / "velopack"
    shutil.rmtree(staging, ignore_errors=True)
    if args.output is None:
        if output.resolve().parent != (root / "dist").resolve():
            raise RuntimeError("The default packaging output resolves outside dist.")
        shutil.rmtree(output, ignore_errors=True)
    elif output.exists() and any(output.iterdir()):
        raise RuntimeError(f"Packaging output already contains files: {output}")
    shutil.copytree(source, staging)
    output.mkdir(parents=True, exist_ok=True)
    command = [
        "dotnet", "tool", "run", "vpk", "--", "pack",
        "--packId", app["pack_id"],
        "--packVersion", os.environ.get("XENIX_PREVIEW_VERSION") or project["version"],
        "--packDir", str(staging),
        "--mainExe", app["main_exe"],
        "--packTitle", app["title"],
        "--packAuthors", app["authors"],
        "--channel", os.environ.get("XENIX_UPDATE_CHANNEL") or app["channel"],
        "--runtime", app["runtime"],
        "--icon", str(root / "src" / "xenix" / "resources" / "logo" / "Xenix.ico"),
        "--outputDir", str(output),
    ]
    epoch = _resolve_build_epoch(root)
    _normalize_mtimes(staging, epoch)
    env = dict(os.environ)
    env["SOURCE_DATE_EPOCH"] = str(epoch)
    subprocess.run(command, cwd=root, check=True, env=env)
    for portable in output.glob("*-Portable.*"):
        portable.unlink()
    prune_missing_assets(output)
    for setup in output.glob("*-Setup.exe"):
        print(f"Windows Setup: {setup.name} ({setup.stat().st_size:,} bytes)")
        if setup.stat().st_size >= 300_000_000:
            print("::warning::Windows Setup reached the 300 MB size target. Review the bundled components.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
