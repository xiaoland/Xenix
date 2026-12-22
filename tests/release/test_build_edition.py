from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts import build_edition


@pytest.fixture
def windows_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(build_edition.shutil, "which", lambda name: "pdm.exe")
    stage = tmp_path / "snapshot"
    stage.mkdir()
    packages = tmp_path / "archives"
    packages.mkdir()
    commands = []

    def install(*, offline: bool, fail: str = "") -> None:
        def run(*command: str) -> None:
            commands.append(command)
            if "export" in command:
                Path(command[-1]).write_text(
                    "apyori==1.1.2 --hash=sha256:abc\n"
                    "setuptools==82.0.1 \\\n    --hash=sha256:def \\\n    --hash=sha256:123\n",
                    encoding="utf-8",
                )
            if fail in command:
                raise subprocess.CalledProcessError(1, command)

        build_edition.install_windows_dependencies(
            stage=stage,
            run=run,
            groups=["desktop", "desktop-build"],
            archives=build_edition.PythonArchives(packages, offline=offline),
        )

    return install, commands, packages


def test_offline_snapshot_checks_lock_and_builds_source_dependencies_from_the_same_hashes(windows_build) -> None:
    install, commands, packages = windows_build
    install(offline=True)
    assert commands[0][1:3] == ("-m", "venv")
    assert "use" in commands[1] and "--no-version-file" in commands[1]
    assert commands[2][1:] == ("lock", "--check")
    assert "desktop,desktop-build" in commands[3] and "--prod" in commands[3]
    assert not any("download" in cmd for cmd in commands)
    backend, application = [cmd for cmd in commands if "install" in cmd]
    for cmd in (backend, application):
        assert {"--no-index", "--require-hashes", "--no-build-isolation", "--no-deps", str(packages)} <= set(cmd)
    assert Path(backend[-1]).read_text().split() == ["setuptools==82.0.1", "--hash=sha256:def", "--hash=sha256:123"]
    assert "apyori==1.1.2 --hash=sha256:abc" in Path(application[-1]).read_text()
    assert commands[-1][-1] == "check"


def test_changed_lock_stops_before_install_or_download(windows_build) -> None:
    install, commands, _ = windows_build
    with pytest.raises(subprocess.CalledProcessError):
        install(offline=False, fail="lock")
    assert commands[-1][1:] == ("lock", "--check")


@pytest.mark.parametrize("offline", [False, True])
def test_invalid_local_archives_only_allow_one_bounded_recovery_when_online(windows_build, offline: bool) -> None:
    install, commands, packages = windows_build
    (packages / "bad.whl").touch()
    with pytest.raises(subprocess.CalledProcessError):
        install(offline=offline, fail="install")
    downloads = [cmd for cmd in commands if "download" in cmd]
    if offline:
        assert not downloads
    else:
        (download,) = downloads
        assert {"--require-hashes", "--timeout", "--retries", "--resume-retries", "--dest", str(packages)} <= set(
            download
        )
        assert "install" in commands[-1] and "--no-index" in commands[-1]
