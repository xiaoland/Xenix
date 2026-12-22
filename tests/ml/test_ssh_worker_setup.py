from pathlib import Path

import pytest

from xenix.exceptions import ValidationError
from xenix.services.ml.ssh_worker_setup import SshWorkerSetupInput, SshWorkerSetupService


def test_append_and_update_managed_host_preserves_other_ssh_config(tmp_path: Path) -> None:
    path = tmp_path / "config"
    backup = tmp_path / "config.xenix.bak"
    previous = b"# Personal config\r\nHost personal\r\n    HostName example.com"
    path.write_bytes(previous)
    setup = SshWorkerSetupService()
    worker = setup.build_worker(SshWorkerSetupInput("ML", "worker1", ssh_alias="ml"))
    setup.write_ssh_config(worker, path)

    added = path.read_bytes()
    assert backup.read_bytes() == previous
    assert added.startswith(previous + b"\r\n\r\n# BEGIN XENIX MANAGED HOST xenix.ml\r\n")
    assert b"Host xenix.ml\r\n    HostName worker1\r\n" in added
    assert added.endswith(b"# END XENIX MANAGED HOST xenix.ml\r\n")

    suffix = b"# another host\nHost keep\n    HostName preserve-me  "
    path.write_bytes(added + suffix)
    setup.write_ssh_config(worker.model_copy(update={"host": "worker2"}), path)
    assert backup.read_bytes() == added + suffix
    assert path.read_bytes() == added.replace(b"HostName worker1", b"HostName worker2") + suffix


@pytest.mark.parametrize(
    "markers",
    [
        ("BEGIN xenix.ml",),
        ("END xenix.ml",),
        ("BEGIN xenix.ml", "END xenix.other"),
        ("BEGIN xenix.ml", "BEGIN xenix.other", "END xenix.other", "END xenix.ml"),
        ("BEGIN xenix.ml", "END xenix.ml", "BEGIN xenix.ml", "END xenix.ml"),
    ],
)
def test_ambiguous_ssh_config_preserves_original_and_backup(tmp_path: Path, markers: tuple[str, ...]) -> None:
    path = tmp_path / "config"
    backup = tmp_path / "config.xenix.bak"
    original = b"".join(
        f"# {direction} XENIX MANAGED HOST {alias}\r\n".encode()
        for direction, alias in (marker.split() for marker in markers)
    ) + b"Host personal\r\n    HostName original"
    path.write_bytes(original)
    backup.write_bytes(b"previous good backup")
    setup = SshWorkerSetupService()
    worker = setup.build_worker(SshWorkerSetupInput("ML", "worker", ssh_alias="ml"))

    with pytest.raises(ValidationError, match="Xenix SSH config"):
        setup.write_ssh_config(worker, path)

    assert path.read_bytes() == original
    assert backup.read_bytes() == b"previous good backup"


def test_worker_enrollment_saves_only_successful_setup(monkeypatch, app_paths):
    from unittest.mock import Mock

    from xenix.services.ml.ssh_worker_setup import SshWorkerSetupResult
    from xenix.services.ml.worker_settings import MLWorkerSettingsService

    setup = SshWorkerSetupService()
    settings = MLWorkerSettingsService(app_paths)
    request = SshWorkerSetupInput("ML", "host", ssh_alias="remote")
    result = SshWorkerSetupResult(setup.build_worker(request), ["ok"])
    monkeypatch.setattr(setup, "setup", Mock(side_effect=[OSError("unavailable"), result]))
    with pytest.raises(OSError):
        setup.setup_and_save(request, settings=settings)
    assert not settings.settings_path.exists()
    assert setup.setup_and_save(request, settings=settings) == result
    assert settings.load().workers[-1] == result.worker
