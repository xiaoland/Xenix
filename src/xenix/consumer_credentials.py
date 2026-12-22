"""The consumer edition keeps one user credential in the OS store per deployment."""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Protocol


@dataclass(frozen=True)
class Credential:
    account_id: str
    token: str = field(repr=False)


class CredentialStore(Protocol):
    def read(self) -> Credential | None: ...
    def write(self, credential: Credential) -> None: ...
    def clear(self) -> None: ...


class WindowsCredentials:
    def __init__(self, api_url: str) -> None:
        self._target = "XenixConsumer/" + sha256(api_url.encode()).hexdigest()

    def read(self) -> Credential | None:
        from win32ctypes.pywin32 import pywintypes, win32cred

        try:
            record = win32cred.CredRead(self._target, win32cred.CRED_TYPE_GENERIC)
        except pywintypes.error as exc:
            if exc.winerror == 1168:  # ERROR_NOT_FOUND
                return None
            raise OSError("Cannot read the Windows credential") from None
        token = record["CredentialBlob"].decode("utf-16-le", errors="replace")
        if not record["UserName"] or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            self.clear()
            raise OSError("Invalid Windows credential")
        return Credential(record["UserName"], token)

    def write(self, credential: Credential) -> None:
        from win32ctypes.pywin32 import pywintypes, win32cred

        try:
            win32cred.CredWrite({
                "Type": win32cred.CRED_TYPE_GENERIC,
                "TargetName": self._target,
                "UserName": credential.account_id,
                "CredentialBlob": credential.token,
                "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE,
            })
        except pywintypes.error:
            raise OSError("Cannot save the Windows credential") from None

    def clear(self) -> None:
        from win32ctypes.pywin32 import pywintypes, win32cred

        try:
            win32cred.CredDelete(self._target, win32cred.CRED_TYPE_GENERIC)
        except pywintypes.error as exc:
            if exc.winerror != 1168:
                raise OSError("Cannot clear the Windows credential") from None


def user_credentials(api_url: str) -> CredentialStore | None:
    if sys.platform == "win32":
        return WindowsCredentials(api_url)
    if sys.platform == "darwin":
        from .macos_credentials import MacCredentials

        return MacCredentials(api_url)
    return None
