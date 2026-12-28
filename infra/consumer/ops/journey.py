"""Use the protected runner's short-lived identity for a single reserved test inbox and read-only trade verification."""
from __future__ import annotations

import base64
import io
import json
import os
from pathlib import Path
import re
import shlex
import sys
import tarfile
from datetime import datetime, timedelta, timezone

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from target import api, target


def control(client, script):
    # Reuse the existing delivery command. No extra public listener, hook, RAM key or service.
    content = ("set -euo pipefail\numask 077\n"
               f"grep -Fqx 'AUTH_PUBLIC_ORIGIN={api}' /etc/xenix/backend.env\n" + script).encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("apply.sh")
        info.size = len(content)
        tar.addfile(info, io.BytesIO(content))
    client.host(buf.getvalue(), "probe")


def cloud(command, challenge, address):
    from deploy_ci import Delivery, oss

    if os.environ.get("GITHUB_REF") != "refs/heads/" + target["branch"]:
        raise ValueError("The runner must use the protected integration branch")
    key_file = Path(os.environ["RUNNER_TEMP"]) / "journey.pem"
    name = address.split("@")[0].removeprefix("qa+")
    inbox = target["delivery"]["MAILBOX_FILE"] + "." + name
    client = Delivery()
    try:
        if command == "prepare":
            key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
            key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                   serialization.NoEncryption()))
            public = key.public_key().public_bytes(serialization.Encoding.PEM,
                                                   serialization.PublicFormat.SubjectPublicKeyInfo)
            control(client, f"echo {base64.b64encode(public).decode()} | base64 -d > {inbox}.pem\n"
                            f"chown xenix:xenix {inbox}.pem\n")
        elif command == "code":
            obj = client.prefix + "message"
            client.keys.add(obj)
            url = client.vpc.presign(oss.PutObjectRequest(bucket=client.bucket, key=obj),
                                     expires=timedelta(minutes=3)).url
            control(client, f"test -f {inbox}.pem\n"
                            f"curl -fsS --max-time 15 -X PUT -H 'Content-Type:' --data-binary @{inbox} "
                            f"{shlex.quote(url)} >/dev/null\nunlink {inbox}\n")
            encrypted = client.store.get_object(oss.GetObjectRequest(bucket=client.bucket, key=obj)).body.read()
            key = serialization.load_pem_private_key(key_file.read_bytes(), password=None)
            return json.loads(key.decrypt(encrypted, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),
                                                                   algorithm=hashes.SHA256(), label=None)))
        elif command == "cleanup":
            key_file.unlink(missing_ok=True)
            control(client, f"rm -f -- {inbox} {inbox}.pem\n")
        elif command == "receipts":
            control(client, """systemctl is-active --quiet xenix-jsj.timer
test ! -e /var/lib/xenix-jsj-view/login-required
cursor=$(journalctl --no-pager -n 1 --show-cursor | sed -n 's/^-- cursor: //p')
test -n "$cursor"
systemctl start xenix-jsj@verify.service
journalctl --no-pager -o cat --after-cursor="$cursor" -u xenix-jsj@verify.service | awk '
/^JSJ verify checked=/ {split($3, a, "="); count+=a[2]; if ($4!="waiting=0" || $5!="conflicts=0") bad=1}
END {exit !(count>0 && !bad)}'
""")
        else:
            raise ValueError("Unknown command")
    finally:
        client.close()


def main():
    os.umask(0o077)
    command, challenge, address = sys.argv[1:]
    if not target["rehearsal"]:
        raise SystemExit("A rehearsal target is required")
    domain = target["delivery"]["MAILBOX_DOMAIN"]
    if not re.fullmatch(r"qa\+[0-9a-f]{20}@" + re.escape(domain), address):
        raise SystemExit("Expected the reserved journey inbox")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        message = cloud(command, challenge, address)
    elif command == "code":
        from test_mail import read_mail
        message = read_mail()
    else:
        return
    if command == "code":
        if (sys.stdout.isatty() or message["subject"] != address or message["challengeId"] != challenge
                or datetime.fromisoformat(message["expiresAt"]) <= datetime.now(timezone.utc)):
            raise SystemExit("The test inbox did not match the active challenge")
        sys.stdout.write(message["code"])


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Transport errors can contain temporary URLs.
        raise SystemExit("Test inbox or channel check failed: " + type(exc).__name__) from None
