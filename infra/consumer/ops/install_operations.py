"""Provision ECS archive and monitoring timers after applying the selected Terraform target."""
import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile

from delivery import command, deliver
from monitor_rules import configure
from target import target, ROOT


def install():
    src = ROOT / 'host/operations'
    buf = io.BytesIO()
    with tempfile.TemporaryDirectory() as work, tarfile.open(fileobj=buf, mode="w:gz", compresslevel=2) as tar:
        libs = Path(work) / "lib"
        subprocess.run(["uv", "pip", "install", "--target", libs, "--python-platform", "x86_64-manylinux_2_28",
                        "--python-version", "3.12", "-r", src / "requirements.txt"], check=True)
        tar.add(libs, arcname="lib")
        for f in src.iterdir():
            if f.is_file():
                tar.add(f, arcname=f.name)
        cfg = {**target["operations"], "project": target["fc"]["logProject"], "region": target["region"],
               "bucket": target["bucket"], "role": target["rolePrefix"] + "Sms", "service": "xenix-" + target["name"]}
        data = json.dumps(cfg).encode()
        info = tarfile.TarInfo("config.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    if command("test ! -e /root/xenix/deploy.tar.gz && echo idle").strip() != "idle":
        raise RuntimeError("Finish the current recovery first")
    deliver(buf.getvalue())
    print(command("""install -d -m755 /opt/xenix/ops
cd /opt/xenix/ops
tar --no-same-owner -xzf /root/xenix/deploy.tar.gz
rm /root/xenix/deploy.tar.gz
chmod -R a+rX .
bash install-archive.sh
install -m644 xenix-monitor.{service,timer} /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now xenix-monitor.timer
systemctl start xenix-monitor.service"""))
    configure()


if __name__ == "__main__":
    install()
