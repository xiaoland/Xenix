from pathlib import Path
from types import SimpleNamespace

import pytest

import xenix.services.update_service as module
from xenix.config import AppPaths
from xenix.services.runtime_activity import ApplicationActivityCoordinator
from xenix.services.update_service import UpdateService, UpdateState


def _paths(root: Path) -> AppPaths:
    return AppPaths(root, root / "config", root / "logs", root / "cache", root / "state", root / "temp", root / "artifacts", root / "resources")


class FakeManager:
    def __init__(self, update=None) -> None:
        self.update = update
        self.applied = False

    def check_for_updates(self):
        return self.update

    def download_updates(self, update_info, progress_callback=None):
        if progress_callback:
            for value in (7, 55, 100):
                progress_callback(value)

    def wait_exit_then_apply_updates(self, update, silent=False, restart=True, restart_args=None):
        self.applied = True


def test_check_download_and_apply(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(module, "APP_UPDATE_FEED_URL", "https://updates.example.test")
    database = tmp_path / "xenix.db"
    import sqlite3
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE sample(value TEXT)")
    info = SimpleNamespace(TargetFullRelease=SimpleNamespace(Version="1.0.1"))
    manager = FakeManager(info)
    service = UpdateService(_paths(tmp_path), database, manager_factory=lambda _: manager, coordinator=ApplicationActivityCoordinator())
    assert service.check().state is UpdateState.UPDATE_AVAILABLE
    progress: list[int] = []
    assert service.download(progress.append).state is UpdateState.READY
    assert progress == [7, 55, 100]
    stopped = []
    service.apply(lambda: stopped.append(True))
    assert manager.applied and stopped == [True]


@pytest.fixture
def ready_update(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "APP_UPDATE_FEED_URL", "https://updates.example.test")
    monkeypatch.setattr(module, "create_update_backup", lambda *args, **kwargs: object())
    coordinator = ApplicationActivityCoordinator()
    manager = FakeManager(SimpleNamespace(TargetFullRelease=SimpleNamespace(Version="2")))
    service = UpdateService(_paths(tmp_path), tmp_path / "db", manager_factory=lambda _: manager, coordinator=coordinator)
    service.check()
    service.download()
    return service, manager, coordinator


@pytest.mark.parametrize("stage", ["backup", "installer"])
def test_pre_handoff_failure_reopens_admission(monkeypatch, ready_update, stage) -> None:
    service, manager, coordinator = ready_update

    def fail(*args, **kwargs):
        assert not coordinator.snapshot().accepting_work
        assert service.check().state is UpdateState.READY
        raise OSError("failed before handoff")

    if stage == "backup":
        monkeypatch.setattr(module, "create_update_backup", fail)
    else:
        monkeypatch.setattr(manager, "wait_exit_then_apply_updates", fail)
    with pytest.raises(OSError):
        service.apply(lambda: pytest.fail("must not shut down"))
    assert service.status.state is UpdateState.FAILED
    assert coordinator.snapshot().accepting_work


def test_busy_keeps_download_but_shutdown_failure_cannot_undo_handoff(ready_update) -> None:
    from xenix.services.runtime_activity import UpdateAdmissionError

    service, manager, coordinator = ready_update
    with coordinator.work("training"), pytest.raises(UpdateAdmissionError):
        service.apply(lambda: pytest.fail("busy"))
    assert service.status.state is UpdateState.READY

    def shutdown():
        assert manager.applied
        assert service.status.state is UpdateState.APPLYING
        raise RuntimeError("quit failed")

    with pytest.raises(RuntimeError, match="quit failed"):
        service.apply(shutdown)
    assert not coordinator.snapshot().accepting_work
    assert service.check().state is service.download().state is UpdateState.APPLYING


def test_failed_recheck_invalidates_previous_offer(monkeypatch, ready_update) -> None:
    service, manager, _ = ready_update

    def fail():
        raise OSError("offline")

    monkeypatch.setattr(manager, "check_for_updates", fail)
    assert service.check().state is UpdateState.FAILED
    with pytest.raises(RuntimeError, match="Check for updates"):
        service.download()
