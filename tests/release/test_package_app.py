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


@pytest.mark.parametrize("system", ["win32", "darwin"])
def test_failed_freeze_keeps_release_settings_and_timestamps_out_of_source(tmp_path, monkeypatch, system):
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
    monkeypatch.setattr(sys, "platform", system)
    if system == "darwin":
        runtime = tmp_path / "venv" / "share" / "xenix"
        runtime.mkdir(parents=True)
        (runtime / "libomp.dylib").touch()
        (runtime / "xenix-vision").touch()
        monkeypatch.setattr(sys, "prefix", str(tmp_path / "venv"))
        monkeypatch.setattr(package_app.platform, "machine", lambda: "arm64")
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
            config = (staged / "_generated_release_config.py").read_text()
            assert ("https://release.invalid/test" in config) == (system == "win32")
            assert (cwd / "build" / "xenix-version-info.txt").exists() == (system == "win32")
            if system == "darwin":
                output = Path(command[command.index("--distpath") + 1])
                assert output == tmp_path.resolve() / "dist" / "macos-arm64"
                assert env["DYLD_LIBRARY_PATH"] == str(runtime)
                assert env["PYINSTALLER_VERIFY_BUNDLE_SIGNATURE"] == "1"
            assert (staged / "main.py").stat().st_mtime == 1700000000
            assert not (source / "_generated_release_config.py").exists()
            raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(package_app.subprocess, "run", fail_freeze)
    with pytest.raises(subprocess.CalledProcessError):
        package_app.main()
    assert len(builds) == 1 and not builds[0].exists()
    assert list(source.iterdir()) == [main]
    assert main.stat().st_mtime_ns == before


@pytest.mark.parametrize("rehearsal", [True, False])
def test_windows_consumer_public_config_has_own_feed_and_no_trial(monkeypatch, rehearsal):
    import runpy
    from types import SimpleNamespace

    monkeypatch.setattr(package_app, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(sys, "argv", ["package_app.py", "--edition", "consumer"])
    monkeypatch.setenv("XENIX_BUILD_COMMIT", "123abcd")
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1700000000")
    monkeypatch.setenv("XENIX_PUBLIC_RELEASE_BUILD", "1")
    monkeypatch.setenv("XENIX_RELEASE_BUILD", "1")
    monkeypatch.setenv("XENIX_TRIAL_LOCK_DAYS", "3")
    monkeypatch.setenv("XENIX_TRIAL_LOCK_STATE_SECRET", "self-hosted-only")
    monkeypatch.setenv("XENIX_TRIAL_PURCHASE_URL", "https://example.invalid/purchase")
    monkeypatch.setenv("RELEASES_OSS_PUBLIC_URL", "https://release.invalid/published/")
    monkeypatch.setenv("XENIX_CONSUMER_UPDATE_FEED", "https://release.invalid/published")
    monkeypatch.setenv("XENIX_CONSUMER_API_URL", "http://127.0.0.1:8788")
    with pytest.raises(ValueError, match="public HTTPS"):
        package_app.main()

    if rehearsal:
        monkeypatch.setenv("XENIX_CONSUMER_WEBSITE_URL", "https://preview.example.org/")
    else:
        monkeypatch.delenv("XENIX_CONSUMER_WEBSITE_URL", raising=False)
    monkeypatch.setenv("XENIX_CONSUMER_API_URL", "https://api.example.invalid")
    monkeypatch.delenv("XENIX_CONSUMER_GATEWAY_URL", raising=False)
    with pytest.raises(ValueError, match="separate"):
        package_app.main()
    monkeypatch.setenv("XENIX_CONSUMER_GATEWAY_URL", "https://ai.example.invalid")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "https://old.invalid")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "Authorization=private")
    monkeypatch.setattr(package_app, "_stage_sources", lambda *_: None)
    monkeypatch.setattr(package_app, "_prepare_knowledge_ocr_catalog", lambda *a, **kw: None)
    monkeypatch.setattr(package_app, "_write_windows_version_info", lambda *a, **kw: None)
    configs = []

    def capture(stage, **kwargs):
        assert kwargs["edition"] == "consumer"
        info = runpy.run_path(str(stage / "src/xenix/_generated_build_info.py"))
        assert info["CONSUMER_WEBSITE_URL"] == ("https://preview.example.org" if rehearsal else "")
        assert info["CONSUMER_API_URL"] == "https://api.example.invalid"
        assert info["CONSUMER_GATEWAY_URL"] == "https://ai.example.invalid"
        configs.append(runpy.run_path(str(stage / "src/xenix/_generated_release_config.py"))["RELEASE_CONFIG"])

    monkeypatch.setattr(package_app, "_run_pyinstaller", capture)
    assert package_app.main() == 0
    config, = configs
    assert config["releases_oss_public_url"] == "https://release.invalid/published/consumer"
    assert config["otel_environment"] == {
        "OTEL_EXPORTER_OTLP_ENDPOINT": "https://api.example.invalid/telemetry",
        "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
        "XENIX_OTEL_EXPORT_LOGS": "true", "XENIX_OTEL_LOGGER": "xenix.telemetry",
    }
    assert config["trial_lock_days"] == 0
    assert not config["trial_lock_state_secret"]
    assert not config["trial_purchase_url"]


def test_preview_downloads_components_without_subscribing_to_an_update_feed():
    from xenix.release_config import ReleaseConfig

    origin = "https://downloads.example.org/preview/alpha"
    config = ReleaseConfig.from_environment({"XENIX_COMPONENT_BASE_URL": origin + "/"})
    assert config.artifact_url("runtime.zip") == origin + "/runtime.zip"
    assert config.update_feed_url == config.setup_url == ""
    assert config.artifact_url("../other.zip") == ""
    stable = ReleaseConfig.from_environment({"RELEASES_OSS_PUBLIC_URL": "https://example.org/stable"})
    assert stable.artifact_url("runtime.zip") == "https://example.org/stable/runtime.zip"
