from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support.paths import project_script


def _load_package_app():
    path = project_script("package_app.py")
    spec = importlib.util.spec_from_file_location("xenix_package_app_for_test", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


package_app = _load_package_app()


def test_windows_pyinstaller_does_not_inherit_ambient_binary_paths(tmp_path: Path) -> None:
    python_prefix = tmp_path / "venv"
    python_base_prefix = tmp_path / "python"
    windows_root = tmp_path / "Windows"
    ambient_binary_path = tmp_path / "ambient-native-runtime"
    for path in (
        python_prefix / "Scripts",
        python_prefix,
        python_base_prefix,
        python_base_prefix / "DLLs",
        windows_root / "System32",
        windows_root,
        ambient_binary_path,
    ):
        path.mkdir(parents=True, exist_ok=True)

    environment = package_app._pyinstaller_environment(
        {
            "PATH": str(ambient_binary_path),
            "SystemRoot": str(windows_root),
            "SOURCE_DATE_EPOCH": "1",
        },
        python_executable=python_prefix / "Scripts" / "python.exe",
        python_prefix=python_prefix,
        python_base_prefix=python_base_prefix,
        platform="win32",
    )

    resolved_paths = [Path(value) for value in environment["PATH"].split(os.pathsep)]
    assert ambient_binary_path.resolve() not in resolved_paths
    assert resolved_paths == [
        (python_prefix / "Scripts").resolve(),
        python_prefix.resolve(),
        python_base_prefix.resolve(),
        (python_base_prefix / "DLLs").resolve(),
        (windows_root / "System32").resolve(),
        windows_root.resolve(),
    ]
    assert environment["SOURCE_DATE_EPOCH"] == "1"


def test_failed_freeze_keeps_release_settings_and_timestamps_out_of_source(tmp_path, monkeypatch):
    source = tmp_path / "src" / "xenix"
    source.mkdir(parents=True)
    main = source / "main.py"
    main.write_text("# developer checkout")
    before = main.stat().st_mtime_ns
    (tmp_path / "scripts").mkdir()
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "1.0.0"\n')
    (tmp_path / "release.toml").write_bytes((package_app.PROJECT_ROOT / "release.toml").read_bytes())
    for name in ("logo.ico", "xenix.spec"):
        (tmp_path / name).touch()
    monkeypatch.setattr(package_app, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["package_app.py"])
    monkeypatch.setenv("XENIX_BUILD_COMMIT", "123abcd")
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1700000000")
    monkeypatch.setenv("RELEASES_OSS_PUBLIC_URL", "https://release.invalid/test")
    monkeypatch.delenv("XENIX_PUBLIC_RELEASE_BUILD", raising=False)
    monkeypatch.delenv("XENIX_RELEASE_BUILD", raising=False)
    builds = []

    def fail_freeze(command, *, cwd, check, env=None):
        if "PyInstaller" in command:
            builds.append(cwd)
            staged = Path(env["PYTHONPATH"]) / "xenix"
            assert "https://release.invalid/test" in (staged / "_generated_release_config.py").read_text()
            assert (staged / "main.py").stat().st_mtime == 1700000000
            assert not (source / "_generated_release_config.py").exists()
            raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(package_app.subprocess, "run", fail_freeze)
    with pytest.raises(subprocess.CalledProcessError):
        package_app.main()
    assert len(builds) == 1 and not builds[0].exists()
    assert list(source.iterdir()) == [main]
    assert main.stat().st_mtime_ns == before
