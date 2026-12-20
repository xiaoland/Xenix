from __future__ import annotations

import json
import logging
import threading
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from typing import Callable, Protocol

from ..build_info import APP_UPDATE_FEED_URL, APP_VERSION
from ..config import AppPaths
from .runtime_activity import ApplicationActivityCoordinator, activity_coordinator
from .update_backup import UpdateBackup, create_update_backup


class UpdateState(StrEnum):
    UNAVAILABLE = "unavailable"
    IDLE = "idle"
    CHECKING = "checking"
    UPDATE_AVAILABLE = "update_available"
    DOWNLOADING = "downloading"
    READY = "ready"
    APPLYING = "applying"
    FAILED = "failed"


@dataclass(frozen=True)
class UpdateStatus:
    state: UpdateState
    installed_version: str
    target_version: str | None = None
    progress: int | None = None
    message: str = ""


class UpdateManagerProtocol(Protocol):
    """安装器返回的不透明更新对象只能交回同一管理器下载和安装。"""

    def check_for_updates(self) -> object | None: ...
    def download_updates(self, update_info: object, progress_callback: Callable[[int], None]) -> None: ...
    def wait_exit_then_apply_updates(self, update: object, *, silent: bool, restart: bool) -> None:
        """成功返回即接管下次退出后的安装与重启。"""
        ...


@dataclass(frozen=True)
class _UpdateOffer:
    manager: UpdateManagerProtocol
    info: object
    version: str

    @classmethod
    def check(cls, manager: UpdateManagerProtocol) -> _UpdateOffer | None:
        info = manager.check_for_updates()
        if info is None:
            return None
        release = getattr(info, "TargetFullRelease", None)
        version = getattr(release, "Version", None) or getattr(release, "version", None)
        return cls(manager, info, str(version or "unknown"))


class UpdateService:
    """串行检查、下载和交接。检查或下载遇到忙碌的服务返回当前状态，安装器接手后不再切换版本。"""

    def __init__(
        self,
        paths: AppPaths,
        database_path: Path,
        *,
        manager_factory: Callable[[str], UpdateManagerProtocol] | None = None,
        coordinator: ApplicationActivityCoordinator = activity_coordinator,
    ) -> None:
        self._paths = paths
        self._database_path = database_path
        self._coordinator = coordinator
        self._lock = threading.RLock()
        self._operation_lock = threading.Lock()
        self._offer: _UpdateOffer | None = None
        self._manager_factory = manager_factory or self._default_manager_factory
        self._status = UpdateStatus(
            UpdateState.IDLE if APP_UPDATE_FEED_URL else UpdateState.UNAVAILABLE,
            APP_VERSION,
            message="Update feed is not configured." if not APP_UPDATE_FEED_URL else "",
        )

    @staticmethod
    def _default_manager_factory(feed_url: str) -> UpdateManagerProtocol:
        import velopack

        return velopack.UpdateManager(feed_url)

    @property
    def status(self) -> UpdateStatus:
        with self._lock:
            return self._status

    def _set(
        self, state: UpdateState, *, target_version: str | None = None, progress: int | None = None, message: str = "",
    ) -> UpdateStatus:
        with self._lock:
            self._status = UpdateStatus(state, APP_VERSION, target_version, progress, message)
            self._persist()
            return self._status

    def _persist(self) -> None:
        path = self._paths.state / "update-state.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self._status), indent=2, sort_keys=True) + "\n", encoding="utf-8")

    def check(self) -> UpdateStatus:
        """每次重新检查都使旧候选失效。失败通过 FAILED 返回。"""
        if not APP_UPDATE_FEED_URL or not self._operation_lock.acquire(blocking=False):
            return self.status
        try:
            if self.status.state is UpdateState.APPLYING:
                return self.status
            self._offer = None
            self._set(UpdateState.CHECKING)
            self._offer = _UpdateOffer.check(self._manager_factory(APP_UPDATE_FEED_URL))
            if self._offer is None:
                return self._set(UpdateState.IDLE, message="Xenix is up to date.")
            return self._set(UpdateState.UPDATE_AVAILABLE, target_version=self._offer.version)
        except Exception as exc:
            logging.getLogger(__name__).exception("Operation failed: %s", exc)
            return self._set(UpdateState.FAILED, message=str(exc))
        finally:
            self._operation_lock.release()

    def download(self, progress: Callable[[int], None] | None = None) -> UpdateStatus:
        """下载最近一次检查命中的版本。没有候选抛 RuntimeError，传输失败返回 FAILED。"""
        if not self._operation_lock.acquire(blocking=False):
            return self.status
        try:
            if self.status.state is UpdateState.APPLYING:
                return self.status
            if self._offer is None:
                raise RuntimeError("Check for updates before downloading.")
            return self._download(self._offer, progress)
        finally:
            self._operation_lock.release()

    def _download(self, offer: _UpdateOffer, progress: Callable[[int], None] | None) -> UpdateStatus:
        def report(value: int) -> None:
            self._set(UpdateState.DOWNLOADING, target_version=offer.version, progress=int(value))
            if progress is not None:
                progress(int(value))

        self._set(UpdateState.DOWNLOADING, target_version=offer.version, progress=0)
        try:
            offer.manager.download_updates(offer.info, report)
            return self._set(UpdateState.READY, target_version=offer.version, progress=100)
        except Exception as exc:
            logging.getLogger(__name__).exception("Operation failed: %s", exc)
            return self._set(UpdateState.FAILED, target_version=offer.version, message=str(exc))

    def apply(self, shutdown: Callable[[], None]) -> UpdateBackup:
        """仅 READY 且没有活动工作时可交接。拒绝准入保留 READY，可稍后重试。

        先关闭工作准入，备份数据库，再委托安装器等候退出。备份或交接失败恢复接单并抛出。
        交接成功后进入 APPLYING 并通知宿主退出。此后即使退出回调失败也不能恢复接单。
        """
        if not self._operation_lock.acquire(blocking=False):
            raise RuntimeError("An update operation is already in progress.")
        try:
            offer = self._offer
            if offer is None or self.status.state is not UpdateState.READY:
                raise RuntimeError("No downloaded update is ready to apply.")
            self._coordinator.begin_update()
            try:
                backup = create_update_backup(
                    self._database_path,
                    self._paths.state / "update-backups",
                    from_version=APP_VERSION,
                    to_version=offer.version,
                )
                offer.manager.wait_exit_then_apply_updates(offer.info, silent=False, restart=True)
            except Exception as exc:
                self._coordinator.cancel_update()
                self._set(UpdateState.FAILED, target_version=offer.version, message=str(exc))
                raise
            try:
                self._set(UpdateState.APPLYING, target_version=offer.version)
            finally:
                shutdown()
            return backup
        finally:
            self._operation_lock.release()
