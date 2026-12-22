"""The consumer desktop session in the current user's macOS Keychain."""

from __future__ import annotations

import json
import re
from hashlib import sha256

from keyring.backends.macOS import Keyring
from keyring.errors import KeyringError

from .consumer_credentials import Credential


class MacCredentials:
    """Store the current account and session together, scoped to the API origin."""

    def __init__(self, api_url: str) -> None:
        self._keychain = Keyring()  # type: ignore[no-untyped-call]
        self._target = "XenixConsumer/" + sha256(api_url.encode()).hexdigest()

    def read(self) -> Credential | None:
        try:
            value = self._keychain.get_password(self._target, "session")
        except KeyringError:
            raise OSError("Cannot read Xenix session from Keychain") from None
        if value is None:
            return None
        try:
            record = json.loads(value)
            if (
                isinstance(record, dict)
                and isinstance(record.get("account_id"), str)
                and record["account_id"]
                and isinstance(record.get("token"), str)
                and re.fullmatch(r"[A-Za-z0-9_-]{43}", record["token"])
            ):
                return Credential(record["account_id"], record["token"])
        except ValueError:
            pass
        self.clear()
        raise OSError("Invalid Xenix session in Keychain")

    def write(self, credential: Credential) -> None:
        value = json.dumps({"account_id": credential.account_id, "token": credential.token})
        try:
            self._keychain.set_password(self._target, "session", value)
        except KeyringError:
            raise OSError("Cannot save Xenix session to Keychain") from None

    def clear(self) -> None:
        try:
            if self._keychain.get_password(self._target, "session") is not None:
                self._keychain.delete_password(self._target, "session")
        except KeyringError:
            raise OSError("Cannot remove Xenix session from Keychain") from None
