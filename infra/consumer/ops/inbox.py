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


def login_mail(raw: bytes, sender: str, recipient: str) -> tuple[str | None, str]:
    message = BytesParser(policy=policy.default).parsebytes(raw)
    receipt = f"Message-ID={message.get('Message-ID', '-')}"
    if message["Subject"] != "Xenix 登录验证码":
        return None, receipt + " unexpected_subject"
    for header, expected in (("From", sender), ("To", recipient)):
        if not message[header] or [a.addr_spec for a in message[header].addresses] != [expected]:
            return None, receipt + " unexpected_" + header.lower()
    body = message.get_body(preferencelist=("plain",))
    if body is None:
        return None, receipt + " missing_plain_text"
    match = re.search(r"验证码是\s*([0-9]{6})(?!\d)", body.get_content())
    if not match:
        return None, receipt + " unrecognized_template"
    return match[1], receipt


class LoginInbox:
    """Take a UID snapshot before requesting mail, so a repeat login cannot reuse an earlier code."""

    def __init__(self, sender: str, recipient: str):
        self.address = recipient
        self.sender = sender
        self.account = os.environ["CONSUMER_IMAP_ADDRESS"]
        self.host = os.environ["CONSUMER_IMAP_HOST"]
        self.candidates: dict[str, str] = {}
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
                    code, receipt = login_mail(parts[0][1], self.sender, self.address)
                    self.candidates[uid.decode()] = receipt
                    if code:
                        return code
                else:
                    self.candidates[uid.decode()] = f"fetch {status}: {parts[0] if parts else 'empty'}"
        return None

    def receive(self) -> str:
        until = time.monotonic() + 150
        while time.monotonic() < until:
            code = self._messages(read_new=True)
            if isinstance(code, str):
                return code
            time.sleep(4)
        raise TimeoutError(f"No matching login email. Previous UIDs: {len(self.previous)}, new mail: {self.candidates}")
