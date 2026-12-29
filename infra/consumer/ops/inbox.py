"""Receive real Xenix login mail over read-only IMAPS. No server or deployment access."""
from __future__ import annotations

from email import policy
from email.parser import BytesParser
import imaplib
import os
import re
import ssl
import time
from uuid import uuid4


def tagged_address(mailbox: str) -> str:
    name, domain = mailbox.split("@")
    return f"{name}+{uuid4().hex}@{domain}"


def matching_code(raw: bytes, sender: str, recipient: str) -> str | None:
    message = BytesParser(policy=policy.default).parsebytes(raw)
    if not message["From"] or not message["To"] or message["Subject"] != "Xenix 登录验证码":
        return None
    if [address.addr_spec for address in message["From"].addresses] != [sender]:
        return None
    if [address.addr_spec for address in message["To"].addresses] != [recipient]:
        return None
    body = message.get_body(preferencelist=("plain",))
    if body is None:
        return None
    match = re.search(r"验证码是\s*([0-9]{6})(?!\d)", body.get_content())
    return match[1] if match else None


class LoginInbox:
    """Take a UID snapshot before requesting mail, so a repeat login cannot reuse an earlier code."""

    def __init__(self, target: dict, recipient: str):
        self.address = recipient
        self.sender = target["mailWorker"]["sender"]
        self.account = os.environ["CONSUMER_IMAP_ADDRESS"]
        self.host = os.environ["CONSUMER_IMAP_HOST"]
        self.previous = self._messages()

    def _messages(self, *, read_new: bool = False):
        with imaplib.IMAP4_SSL(self.host, ssl_context=ssl.create_default_context(), timeout=15) as client:
            client.login(self.account, os.environ["CONSUMER_IMAP_PASSWORD"])
            if client.select("INBOX", readonly=True)[0] != "OK":
                raise RuntimeError("Cannot open the automation inbox")
            status, matches = client.uid("search", None, "TO", f'"{self.address}"')
            if status != "OK":
                raise RuntimeError("Cannot query login mail")
            uids = matches[0].split()
            if not read_new:
                return set(uids)
            for uid in reversed(uids):
                if uid in self.previous:
                    continue
                status, parts = client.uid("fetch", uid, "(BODY.PEEK[])")
                if status == "OK" and parts and isinstance(parts[0], tuple):
                    code = matching_code(parts[0][1], self.sender, self.address)
                    if code:
                        return code
        return None

    def receive(self) -> str:
        until = time.monotonic() + 150
        while time.monotonic() < until:
            code = self._messages(read_new=True)
            if isinstance(code, str):
                return code
            time.sleep(4)
        raise TimeoutError("No matching new login email was received")
