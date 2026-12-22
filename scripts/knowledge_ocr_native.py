
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tarfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .knowledge_ocr_inputs import NATIVE_ROOT, KnowledgeOcrRuntimeLock, ToolchainLock, sha256_file


def _run(command: list[str], *, cwd: Path | None = None) -> None:
    print("+", subprocess.list2cmdline(command), flush=True)
    subprocess.run(command, cwd=cwd, check=True)


def _visual_studio_installations() -> list[Path]:
    candidates: list[Path] = []
    vswhere = (
        Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)"))
        / "Microsoft Visual Studio"
        / "Installer"
        / "vswhere.exe"
    )
    if vswhere.is_file():
        result = subprocess.run(
            [
                str(vswhere),
                "-all",
                "-products",
                "*",
                "-requires",
                "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                "-property",
                "installationPath",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            candidates.extend(
                Path(line.strip())
                for line in result.stdout.splitlines()
                if line.strip()
            )
    for environment, default in (
        ("ProgramFiles", "C:/Program Files"),
        ("ProgramFiles(x86)", "C:/Program Files (x86)"),
    ):
        root = Path(os.environ.get(environment, default)) / "Microsoft Visual Studio"
        if root.is_dir():
            candidates.extend(
                path
                for path in root.glob("*/*")
                if path.is_dir() and path.name != "Installer"
            )
    unique: list[Path] = []
    seen: set[Path] = set()
    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved not in seen and resolved.is_dir():
            seen.add(resolved)
            unique.append(resolved)
    return unique


def _resolve_cmake() -> str:
    configured = os.environ.get("XENIX_CMAKE", "").strip()
    if configured:
        path = Path(configured).resolve()
        if path.is_file():
            return str(path)
        raise RuntimeError("XENIX_CMAKE does not name an existing executable.")
    for installation in _visual_studio_installations():
        candidate = (
            installation
            / "Common7"
            / "IDE"
            / "CommonExtensions"
            / "Microsoft"
            / "CMake"
            / "CMake"
            / "bin"
            / "cmake.exe"
        )
        if candidate.is_file():
            return str(candidate)
    discovered = shutil.which("cmake")
    if discovered:
        return discovered
    raise RuntimeError("CMake was not found; install the Visual Studio C++ CMake tools.")


def prepare_source(lock: KnowledgeOcrRuntimeLock, source: Path) -> Path:
    expected_commit = lock.paddleocr.commit
    if not source.exists():
        _run(
            [
                "git",
                "clone",
                "--filter=blob:none",
                "--no-checkout",
                lock.paddleocr.repository,
                str(source),
            ]
        )
    _run(["git", "fetch", "--depth=1", "origin", expected_commit], cwd=source)
    _run(["git", "checkout", "--detach", expected_commit], cwd=source)
    actual = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=source,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if actual != expected_commit:
        raise RuntimeError("PaddleOCR source commit does not match the runtime lock.")
    patch = NATIVE_ROOT / "patches" / "paddleocr-v3.7.0-xenix.patch"
    check = subprocess.run(
        ["git", "apply", "--check", str(patch)],
        cwd=source,
        capture_output=True,
    )
    if check.returncode == 0:
        _run(["git", "apply", str(patch)], cwd=source)
    elif subprocess.run(
        ["git", "apply", "--reverse", "--check", str(patch)],
        cwd=source,
        capture_output=True,
    ).returncode != 0:
        raise RuntimeError("The pinned PaddleOCR compatibility patch cannot be applied.")
    return source


def _safe_extract_tar(archive: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as package:
        for member in package.getmembers():
            target = (destination / member.name).resolve()
            target.relative_to(destination.resolve())
            if member.issym() or member.islnk():
                raise RuntimeError("Knowledge OCR input archive contains a link.")
        package.extractall(destination, filter="data")


def safe_extract_zip(archive: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as package:
        for member in package.infolist():
            target = (destination / member.filename).resolve()
            target.relative_to(destination.resolve())
        package.extractall(destination)


def _single_directory(root: Path) -> Path:
    entries = [path for path in root.iterdir() if path.name != "__MACOSX"]
    if len(entries) != 1 or not entries[0].is_dir():
        raise RuntimeError(f"Expected one extracted directory under {root}.")
    return entries[0]


def _source_tree(root: Path) -> Path:
    """Accept dependency archives that are either rooted or flat."""

    entries = [path for path in root.iterdir() if path.name != "__MACOSX"]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    if entries:
        return root
    raise RuntimeError(f"Expected a source tree under {root}.")


def remove_tree(path: Path) -> None:
    """Remove a generated tree, including Git's read-only pack indexes."""

    def clear_readonly(function: Any, target: str, _exception: BaseException) -> None:
        os.chmod(target, stat.S_IWRITE)
        function(target)

    shutil.rmtree(path, onexc=clear_readonly)


def _opencv_root(stage: Path) -> Path | None:
    configs = stage.rglob("OpenCVConfig.cmake")
    config = next(
        (
            candidate
            for candidate in configs
            if candidate.as_posix().endswith("x64/vc16/lib/OpenCVConfig.cmake")
        ),
        None,
    )
    if config is None:
        return None
    root = config.parent.parent.parent.parent
    required = (
        config,
        root / "x64/vc16/bin/opencv_world470.dll",
        root / "x64/vc16/lib/opencv_world470.lib",
    )
    return root if all(path.is_file() for path in required) else None


def _extract_opencv(archive: Path, destination: Path) -> Path:
    """Extract the locked OpenCV self-extractor without waiting indefinitely."""

    process = subprocess.Popen([str(archive), f"-o{destination}", "-y"])
    deadline = time.monotonic() + 120
    try:
        return _await_opencv_sdk(process, destination, deadline)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)


def _await_opencv_sdk(process: subprocess.Popen[bytes], destination: Path, deadline: float) -> Path:
    ready_since: float | None = None
    while True:
        root = _opencv_root(destination)
        returncode = process.poll()
        if returncode is not None:
            if root is None:
                raise RuntimeError("Locked OpenCV self-extractor did not produce its SDK.")
            if returncode != 0:
                raise RuntimeError("Locked OpenCV self-extractor failed.")
            return root
        if root is not None and ready_since is None:
            ready_since = time.monotonic()
        elif root is not None and ready_since is not None and time.monotonic() - ready_since >= 2:
            _stop_opencv_extractor(process)
            return root
        if time.monotonic() >= deadline:
            raise RuntimeError("Locked OpenCV self-extractor timed out.")
        time.sleep(0.2)


def _stop_opencv_extractor(process: subprocess.Popen[bytes]) -> None:
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)


@dataclass(frozen=True)
class ExtractedInputs:
    paddle_sdk: Path
    opencv_sdk: Path
    detection_model: Path
    recognition_model: Path


@dataclass(frozen=True)
class NativeRuntimeBuild:
    workspace: Path
    source: Path
    inputs: ExtractedInputs
    worker: Path
    vcomp: Path


def extract_inputs(
    downloads: dict[str, Path],
    work: Path,
    source: Path,
) -> ExtractedInputs:
    extracted = work / "extracted"
    if extracted.exists():
        shutil.rmtree(extracted)
    extracted.mkdir(parents=True)

    paddle_stage = extracted / "paddle"
    safe_extract_zip(downloads["paddle_inference"], paddle_stage)
    paddle_root = next(
        path.parent.parent.parent
        for path in paddle_stage.rglob("paddle/include/paddle_inference_api.h")
    )

    opencv_stage = extracted / "opencv"
    opencv_stage.mkdir()
    opencv_root = _extract_opencv(downloads["opencv"], opencv_stage)

    model_stage = extracted / "models"
    detection_stage = model_stage / "detection"
    recognition_stage = model_stage / "recognition"
    _safe_extract_tar(downloads["detection_model"], detection_stage)
    _safe_extract_tar(downloads["recognition_model"], recognition_stage)
    detection_model = _single_directory(detection_stage)
    recognition_model = _single_directory(recognition_stage)

    cpp_root = source / "deploy" / "cpp_infer"
    third_party = cpp_root / "third_party"
    for download_name, directory_name in (
        ("abseil", "abseil-cpp"),
        ("clipper", "clipper_ver6.4.2"),
        ("nlohmann", "nlohmann"),
    ):
        target = third_party / directory_name
        if target.exists():
            shutil.rmtree(target)
        temporary = extracted / f"third-party-{download_name}"
        _safe_extract_tar(downloads[download_name], temporary)
        shutil.copytree(_source_tree(temporary), target)
    shutil.copy2(downloads["dirent"], cpp_root / "dirent.h")
    return ExtractedInputs(paddle_root, opencv_root, detection_model, recognition_model)


def build_worker(
    lock: KnowledgeOcrRuntimeLock,
    *,
    work: Path,
    source: Path,
    inputs: ExtractedInputs,
) -> Path:
    build = work / "cmake"
    if build.exists():
        shutil.rmtree(build)
    toolchain = lock.toolchain
    cmake = _resolve_cmake()
    _run(
        [
            cmake,
            "-S",
            str(NATIVE_ROOT),
            "-B",
            str(build),
            "-G",
            toolchain.generator,
            "-A",
            toolchain.architecture,
            f"-DXENIX_PADDLEOCR_SOURCE={source}",
            f"-DXENIX_BUILD_WORKSPACE={work}",
            f"-DPADDLE_LIB={inputs.paddle_sdk}",
            f"-DOPENCV_DIR={inputs.opencv_sdk}",
            "-DWITH_GPU=OFF",
            "-DWITH_MKL=ON",
            # Upstream's Windows shared branch links the .dll itself. Its
            # "static" branch correctly selects Paddle's import .lib while
            # the resulting worker still loads the pinned runtime DLLs.
            "-DWITH_STATIC_LIB=ON",
            # Clipper sets this cache variable too late for Abseil during a
            # first clean configure. Set it up front so Abseil builds the one
            # DLL that PaddleOCR's target graph expects on Windows.
            "-DBUILD_SHARED_LIBS=ON",
            "-DUSE_FREETYPE=OFF",
        ]
    )
    _run([cmake, "--build", str(build), "--config", "Release", "--target", "ppocr"])
    candidates = list(build.rglob("xenix-ocr.exe"))
    if len(candidates) != 1:
        raise RuntimeError("The native OCR build did not produce exactly one worker.")
    return candidates[0]


def find_runtime_file(root: Path, name: str) -> Path:
    candidates = [path for path in root.rglob(name) if path.is_file()]
    if not candidates:
        raise RuntimeError(f"Required native OCR dependency is missing: {name}")
    candidates.sort(key=lambda path: (len(path.parts), str(path)))
    return candidates[0]


def verify_vcomp(path: Path, toolchain: ToolchainLock) -> None:
    if (
        path.stat().st_size != toolchain.vcomp140_bytes
        or sha256_file(path) != toolchain.vcomp140_sha256
    ):
        raise RuntimeError(
            "vcomp140.dll does not match the pinned MSVC redistributable; "
            "set --vcomp140 to the exact locked file."
        )


def resolve_vcomp(
    configured: Path | None,
    toolchain: ToolchainLock,
) -> Path:
    candidates: list[Path] = []
    if configured is not None:
        candidates.append(configured.resolve())
    environment = os.environ.get("XENIX_VCOMP140_PATH", "").strip()
    if environment:
        candidates.append(Path(environment).resolve())
    for installation in _visual_studio_installations():
        redist = installation / "VC" / "Redist" / "MSVC"
        locked = (
            redist
            / toolchain.vcomp140_version
            / "x64"
            / "Microsoft.VC143.OpenMP"
            / "vcomp140.dll"
        )
        candidates.append(locked)
        if redist.is_dir():
            candidates.extend(
                sorted(
                    redist.glob("*/x64/Microsoft.VC143.OpenMP/vcomp140.dll"),
                    reverse=True,
                )
            )
    system_root = Path(os.environ.get("SystemRoot", "C:/Windows"))
    candidates.append(system_root / "System32" / "vcomp140.dll")
    checked: set[Path] = set()
    for candidate in candidates:
        if candidate in checked or not candidate.is_file():
            continue
        checked.add(candidate)
        try:
            verify_vcomp(candidate, toolchain)
        except RuntimeError:
            continue
        return candidate
    raise RuntimeError(
        "The exact locked vcomp140.dll was not found; pass --vcomp140 or set "
        "XENIX_VCOMP140_PATH."
    )
