"""Install a native macOS desktop environment using the selected venv's Python."""

from __future__ import annotations

import argparse
import hashlib
import io
from pathlib import Path
import platform
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import urllib.request
import zipfile

from macos_native import build_vision


ROOT = Path(__file__).resolve().parents[1]
# LLVM OpenMP 21.1.8, conda-forge. XGBoost and LightGBM must use one runtime.
_OPENMP = {
    "arm64": (
        "osx-arm64/llvm-openmp-21.1.8-hc225544_2.conda",
        "74093c0f1169da8d16f1cf722062f388ad9bc9a5b0c3f43cdaf54763a2fa6a70",
    ),
    "x86_64": (
        "osx-64/llvm-openmp-21.1.8-h8e721bf_2.conda",
        "2533db6470221b80403a7a54d1cf1069128cc8efd61b66226b10ea8e4bce92d8",
    ),
}


def install_openmp(architecture: str, destination: Path) -> None:
    filename, digest = _OPENMP[architecture]
    archive = destination / Path(filename).name
    destination.mkdir(parents=True, exist_ok=True)
    if archive.is_file() and hashlib.sha256(archive.read_bytes()).hexdigest() == digest:
        data = archive.read_bytes()
    else:
        with urllib.request.urlopen(f"https://conda.anaconda.org/conda-forge/{filename}", timeout=60) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("OpenMP archive failed SHA-256 validation")
        archive.write_bytes(data)
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        for section, member, output in (
            ("pkg", "lib/libomp.dylib", "libomp.dylib"),
            ("info", "info/licenses/openmp/LICENSE.TXT", "LLVM-OpenMP-LICENSE.txt"),
        ):
            packed = package.read(f"{section}-{archive.stem}.tar.zst")
            with tarfile.open(fileobj=io.BytesIO(packed), mode="r:zst") as files:
                source = files.extractfile(member)
                if source is None:
                    raise ValueError(f"Missing {member} in OpenMP archive")
                (destination / output).write_bytes(source.read())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dev", action="store_true", help="Include tests and static checks.")
    args = parser.parse_args()
    arch = platform.machine()
    if sys.platform != "darwin" or arch not in _OPENMP or sys.prefix == sys.base_prefix:
        parser.error("Run from an arm64 or x86_64 macOS virtual environment.")
    subprocess.run(["pdm", "lock", "--check"], cwd=ROOT, check=True)
    with TemporaryDirectory() as directory:
        requirements = Path(directory) / "requirements.txt"
        groups = ["-G", "dev", "-G", "headless", "-G", "release"] if args.dev else ["--prod"]
        subprocess.run(
            ["pdm", "export", "-G", "desktop", "-G", "desktop-build", *groups, "-o", str(requirements)],
            cwd=ROOT, check=True,
        )
        overrides = ["--overrides", "scripts/macos-intel.txt"] if arch == "x86_64" else []
        subprocess.run(
            ["uv", "pip", "install", "--exact", "--python", sys.executable, "--require-hashes", *overrides, "-r", str(requirements)],
            cwd=ROOT, check=True,
        )
    install_openmp(arch, Path(sys.prefix) / "share" / "xenix")
    build_vision()
    for command in (["agent_skills.py", "generate"], ["compile_translations.py"]):
        subprocess.run([sys.executable, *command], cwd=ROOT / "scripts", check=True)


if __name__ == "__main__":
    main()
