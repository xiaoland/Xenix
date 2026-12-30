"""Update the poller without deploying the app or creating a checkout."""

import hashlib
import io
import re
import sys
import tarfile
from pathlib import Path

from delivery import command, deliver
from target import render

root = Path(__file__).resolve().parents[3]
worker = root / "infra/consumer/jinshuju"


def install(merchant: str, *forms: str) -> None:
    if not forms or not all(re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value) for value in (merchant, *forms)):
        raise ValueError("Expected a merchant and at least one form token")
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for name in (
            "browser.mjs", "reader-policy.mjs", "read.py", "view", "desk", "poll", "install-worker",
            "xenix-jsj@.service", "xenix-jsj.timer", "xenix-jsj-viewer.service", "xenix-jsj-viewer.socket",
        ):
            data = render(worker / name)
            item = tarfile.TarInfo(name)
            item.size = len(data)
            archive.addfile(item, io.BytesIO(data))
        archive.add(root / "backend/dist/services/jinshuju-reader.mjs", arcname="jinshuju-reader.mjs")
    pkg = stream.getvalue()
    if command("test ! -e /root/xenix/deploy.tar.gz && echo idle").strip() != "idle":
        raise RuntimeError("Finish the current release first")
    deliver(pkg)
    command(f"""exec 8>/run/xenix-deploy.lock
flock -n 8
test ! -L /root/xenix/deploy.tar.gz
echo '{hashlib.sha256(pkg).hexdigest()}  /root/xenix/deploy.tar.gz' |sha256sum -c -
d=$(mktemp -d)
trap 'rm -rf -- "$d"; unlink /root/xenix/deploy.tar.gz' EXIT
cd "$d"
tar -xzf /root/xenix/deploy.tar.gz
bash install-worker {merchant} {' '.join(forms)}
""")


if __name__ == "__main__":
    install(*sys.argv[1:])
