"""File fingerprints and cell setup identities for benchmark reports."""

from __future__ import annotations

from hashlib import sha256
import inspect
from pathlib import Path
import platform
import subprocess
import sys


from .contracts import (
    BenchmarkCase,
    BenchmarkIdentity,
)



def repository_identity() -> BenchmarkIdentity:
    project_root = _project_root()
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=project_root,
            check=False,
            capture_output=True,
            text=True,
        )
        dirty = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=project_root,
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError:
        return BenchmarkIdentity()
    return BenchmarkIdentity(
        repository_commit=commit.stdout.strip() if commit.returncode == 0 else None,
        repository_dirty=bool(dirty.stdout.strip()) if dirty.returncode == 0 else None,
    )


def _project_root() -> Path:
    """Resolve the repository root by locating ``pyproject.toml``."""
    for parent in Path(__file__).resolve().parents:
        if (parent / "pyproject.toml").is_file():
            return parent
    raise RuntimeError("project_root_not_found")


def case_definition_sha256(case: BenchmarkCase) -> str | None:
    try:
        source = inspect.getsourcefile(type(case))
        path = Path(source) if source is not None else None
        return sha256_file(path) if path is not None and path.is_file() else None
    except (OSError, TypeError):
        return None


def runtime_sha256() -> str:
    project_root = _project_root()
    lock_path = project_root / "pdm.lock"
    lock_sha = sha256_file(lock_path) if lock_path.is_file() else "unavailable"
    infrastructure_root = Path(__file__).resolve().parent
    benchmark_runtime_files = (
        "benchmark_cell.py",
        "benchmark_identity.py",
        "benchmark_judging.py",
        "benchmark_reporting.py",
        "benchmark_settings.py",
        "benchmark_subject.py",
        "budgets.py",
        "case_support.py",
        "contracts.py",
        "headed.py",
        "judge.py",
        "pytest_plugin.py",
        "runner.py",
    )
    components = [sys.version, sys.platform, platform.machine(), lock_sha]
    components.extend(
        f"{name}:{sha256_file(infrastructure_root / name)}"
        for name in benchmark_runtime_files
    )
    return sha256_text("|".join(components))


def sha256_file(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1_048_576):
            digest.update(chunk)
    return digest.hexdigest().upper()


def sha256_text(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest().upper()
