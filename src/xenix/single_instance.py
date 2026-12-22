from __future__ import annotations

import ctypes
import sys
from pathlib import Path
from typing import BinaryIO


ERROR_ALREADY_EXISTS = 183
if sys.platform == "win32":
    _kernel32 = ctypes.windll.kernel32
else:
    _kernel32 = None


class SingleInstanceError(RuntimeError):
    pass


class SingleInstanceGuard:
    def __init__(self, name: str = "Local\\dev.lanzhijiang.xenix.gui") -> None:
        self._handle = None
        if _kernel32 is None:
            return
        handle = _kernel32.CreateMutexW(None, False, name)
        if not handle:
            raise OSError(ctypes.get_last_error(), "CreateMutexW failed")
        if _kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            _kernel32.CloseHandle(handle)
            raise SingleInstanceError("Xenix is already running for this Windows user.")
        self._handle = handle

    def close(self) -> None:
        if self._handle is not None and _kernel32 is not None:
            _kernel32.CloseHandle(self._handle)
            self._handle = None

    def __del__(self) -> None:
        self.close()


def lock_workspace(home: Path) -> SingleInstanceGuard | BinaryIO:
    """Desktop and headless processes must not open the same workspace."""
    if sys.platform == "win32":
        from .runtime_profile import workspace_mutex_name

        return SingleInstanceGuard(workspace_mutex_name(home))

    import fcntl

    from .config import get_app_paths

    state = get_app_paths(home=home).state
    state.mkdir(parents=True, exist_ok=True)
    # Keep the established headless lock name and inode across restarts.
    lock = (state / "headless.lock").open("a+b")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        raise SingleInstanceError("Xenix is already running for this workspace.") from None
    return lock
