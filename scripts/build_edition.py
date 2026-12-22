"""Build one edition from a Git revision in a fresh environment."""

from __future__ import annotations

import argparse
import gzip
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=ROOT, encoding="utf-8").strip()


def archive(commit: str, destination: Path, paths: list[str] | None = None) -> None:
    subprocess.run(
        ["git", "archive", "--format=tar", f"--output={destination}", commit, *(paths or [])],
        cwd=ROOT, check=True,
    )


@dataclass(frozen=True)
class PythonArchives:
    """Offline builds may only install locked archives already in this directory."""

    directory: Path
    offline: bool


def install_windows_dependencies(
    *,
    stage: Path,
    run: Callable[..., None],
    groups: list[str],
    archives: PythonArchives,
) -> str:
    """Install only the selected Git revision's hashed Windows dependencies."""
    pdm = shutil.which("pdm")
    if not pdm:
        raise RuntimeError("PDM must be installed on the build host.")
    venv = stage / ".venv"
    python = str(venv / "Scripts" / "python.exe")
    run(sys.executable, "-m", "venv", str(venv))
    run(pdm, "use", "--no-version-file", "-f", python)
    run(pdm, "lock", "--check")
    requirements = stage.parent / "requirements.txt"
    run(pdm, "export", "--prod", "-G", ",".join(groups), "--no-extras", "-o", str(requirements))

    # The two source distributions (apyori and jieba) require setuptools.
    # Bootstrap it from this same export so building them needs no second index.
    backend = stage.parent / "build-backend.txt"
    entries = requirements.read_text(encoding="utf-8").replace("\\\n", "").splitlines()
    setuptools = next((line for line in entries if line.startswith("setuptools==")), None)
    if not setuptools:
        raise RuntimeError("The desktop-build lock must include setuptools for source distributions.")
    backend.write_text(setuptools + "\n", encoding="utf-8")

    pip = [python, "-m", "pip", "--isolated", "--disable-pip-version-check", "--no-input"]
    packages = archives.directory
    packages.mkdir(parents=True, exist_ok=True)
    warm = any(packages.iterdir())
    for manifest in (backend, requirements):
        locked = ["--require-hashes", "--no-deps", "--no-build-isolation", "-r", str(manifest)]
        install = [*pip, "install", "--no-cache-dir", "--no-compile", "--no-index", "--find-links", str(packages), *locked]
        if archives.offline:
            run(*install)
            continue
        if warm:
            try:
                run(*install)
                continue
            except subprocess.CalledProcessError:
                print("Local Python archives were insufficient. Fetching locked packages.", flush=True)
        run(
            *pip, "download", "--retries", "4", "--resume-retries", "4", "--timeout", "30",
            "--dest", str(packages), *locked,
        )
        run(*install)
    run(*pip, "check")
    return python


def build_windows(
    *, edition: str, release: dict, commit: str, temporary: Path, output: Path, ocr: Path | None,
    archives: PythonArchives,
) -> None:
    if sys.platform != "win32":
        raise SystemExit("The desktop editions build on Windows.")
    target = release["editions"][edition]
    source_archive = temporary / "source.tar"
    archive(commit, source_archive)
    stage = temporary / "source"
    stage.mkdir()
    with tarfile.open(source_archive) as source:
        source.extractall(stage, filter="data")
    if ocr is not None:
        shutil.copytree(ocr, stage / "dist" / "knowledge-ocr")

    environment = {
        **os.environ,
        "PDM_CHECK_UPDATE": "false",
        "PDM_IGNORE_ACTIVE_VENV": "1",
        "PYINSTALLER_CONFIG_DIR": str(temporary / "pyinstaller-cache"),
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "SOURCE_DATE_EPOCH": git("show", "-s", "--format=%ct", commit),
        "XENIX_BUILD_COMMIT": commit,
    }
    for name in (
        "VIRTUAL_ENV", "PDM_PROJECT_ROOT", "PDM_PROJECT", "PDM_PYTHON", "PDM_LOCKFILE", "PDM_IN_VENV", "PYTHONPATH",
    ):
        environment.pop(name, None)

    def run(*command: str) -> None:
        subprocess.run(command, cwd=stage, env=environment, check=True)

    python = install_windows_dependencies(
        stage=stage, run=run, groups=target["dependency_groups"], archives=archives,
    )
    run("dotnet", "tool", "restore")
    bundle_root = stage / "dist" / "bundle"
    run(python, "scripts/package_app.py", "--edition", edition, "--dist-dir", str(bundle_root))
    app = release["application"] | target
    bundle = bundle_root / Path(app["main_exe"]).stem
    run(python, "scripts/verify_packaged_smoke.py", "--executable", str(bundle / app["main_exe"]))
    run(
        python, "scripts/package_velopack.py", "--edition", edition,
        "--source", str(bundle), "--output", str(output),
    )
    # Keep the catalog-bound component with the candidate for offline smoke
    # and publication to this edition's own feed.
    shutil.copytree(bundle_root / "knowledge-vector", output / "knowledge-vector")


def build_container(
    *, target: dict, version: str, commit: str, temporary: Path, export_image: bool, output: Path,
) -> str:
    docker = ["docker"] if shutil.which("docker") else ["wsl", "--exec", "docker"]
    image = f"{target['image']}:{version}-{commit[:12]}"
    context = temporary / "context.tar"
    archive(commit, context, ["pyproject.toml", "pdm.lock", "src", "scripts/agent_skills.py", target["dockerfile"]])
    stage = temporary / "context"
    stage.mkdir()
    with tarfile.open(context) as source:
        source.extractall(stage, filter="data")
    subprocess.run(
        [
            *docker, "build", "--platform", target["platform"], "--file", target["dockerfile"],
            "--build-arg", f"XENIX_ENTRY={target['entry']}",
            "--build-arg", f"XENIX_DEPENDENCY_GROUPS={','.join(target['dependency_groups'])}",
            "--label", f"org.opencontainers.image.revision={commit}",
            "--label", f"org.opencontainers.image.version={version}", "--tag", image, ".",
        ],
        cwd=stage, check=True,
    )
    if export_image:
        command = [*docker, "image", "save", image]
        with subprocess.Popen(command, stdout=subprocess.PIPE) as exported:
            assert exported.stdout is not None
            with exported.stdout, gzip.open(output / f"{target['image']}.tar.gz", "wb", compresslevel=1) as compressed:
                shutil.copyfileobj(exported.stdout, compressed, 1024 * 1024)
            if exported.wait() != 0:
                raise subprocess.CalledProcessError(exported.returncode, command)
    return image


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("edition", choices=("self-hosted", "consumer", "headless"))
    parser.add_argument("--ref", default="HEAD", help="Git revision to build, default HEAD.")
    parser.add_argument("--output", type=Path, help="An empty output directory.")
    parser.add_argument("--ocr-dir", type=Path, help="Directory with the existing Windows OCR runtime catalog and archive.")
    parser.add_argument(
        "--python-packages", type=Path, help="Windows wheel and source archive cache (default build/edition-packages).",
    )
    parser.add_argument(
        "--offline-python", action="store_true", help="Require all Windows Python archives locally, without PyPI.",
    )
    parser.add_argument("--export-image", action="store_true", help="Save an importable archive of the Headless image.")
    args = parser.parse_args()
    if args.edition == "headless" and (args.python_packages or args.offline_python):
        parser.error("--python-packages and --offline-python apply only to Windows editions.")
    commit = git("rev-parse", "--verify", "--end-of-options", f"{args.ref}^{{commit}}")
    release = tomllib.loads(git("show", f"{commit}:release.toml"))
    target = release["editions"][args.edition]
    version = tomllib.loads(git("show", f"{commit}:pyproject.toml"))["project"]["version"]
    output = (args.output or ROOT / "dist" / "editions" / args.edition / commit[:12]).resolve()
    if output.exists() and any(output.iterdir()):
        parser.error(f"Output directory already contains files: {output}")

    builds = ROOT / ".runtime" / "build"
    builds.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=f"{args.edition}-", dir=builds) as name:
        temporary = Path(name).resolve()
        artifacts = temporary / "artifacts"
        artifacts.mkdir()
        manifest = {"edition": args.edition, "commit": commit, "version": version, "platform": target["platform"]}
        if target["builder"] == "windows":
            existing_ocr = ROOT / "dist" / "knowledge-ocr"
            ocr = args.ocr_dir or (existing_ocr if existing_ocr.exists() else None)
            build_windows(
                edition=args.edition, release=release, commit=commit, temporary=temporary,
                output=artifacts, ocr=ocr,
                archives=PythonArchives(
                    directory=(args.python_packages or ROOT / "build/edition-packages").resolve(),
                    offline=args.offline_python,
                ),
            )
        else:
            manifest["image"] = build_container(
                target=target, version=version, commit=commit, temporary=temporary,
                export_image=args.export_image, output=artifacts,
            )
        (artifacts / "build.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        shutil.copytree(artifacts, output, dirs_exist_ok=True)
    print(output)


if __name__ == "__main__":
    main()
