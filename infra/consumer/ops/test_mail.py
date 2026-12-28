"""Read only a synthetic challenge. The operator private key never leaves this machine."""

import base64
import datetime
import json
import sys

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from delivery import command, priv
from target import target


def read_mail():
    payload = command("base64 -w0 " + target["delivery"]["MAILBOX_FILE"])
    key = serialization.load_pem_private_key((priv / "mailbox.pem").read_bytes(), password=None)
    return json.loads(
        key.decrypt(
            base64.b64decode(payload),
            padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
        )
    )


if __name__ == "__main__":
    data = read_mail()
    if not data["subject"].endswith("@" + target["delivery"]["MAILBOX_DOMAIN"]) or datetime.datetime.fromisoformat(
        data["expiresAt"]
    ) <= datetime.datetime.now(datetime.timezone.utc):
        raise SystemExit("No valid challenge")
    if not sys.stdout.isatty():
        raise SystemExit("Use a private terminal")
    print(data["subject"], data["code"])
