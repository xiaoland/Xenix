"""Install the checksum-pinned core Collector on the staging ECS, without a public listener."""

import base64
import hashlib
import sys
from pathlib import Path

from delivery import command, deliver

# https://github.com/open-telemetry/opentelemetry-collector-releases/releases/tag/v0.167.0
SHA = "e8a6ff7207221f7db70772c3eb9fdacee8d90153c8809fb34cfc2bf3037b02b2"
HOST = Path(__file__).resolve().parents[1] / "host"


def install(archive: Path):
    raw = archive.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SHA:
        raise ValueError("Expected upstream otelcol_0.167.0_linux_amd64.tar.gz")
    if command("test ! -e /root/xenix/deploy.tar.gz && echo idle").strip() != "idle":
        raise RuntimeError("Finish the current staging release first")
    deliver(raw)

    def encode(name):
        return base64.b64encode((HOST / name).read_bytes()).decode()

    print(command(f"""cd /opt/xenix
exec 9>/run/xenix-deploy.lock
flock -n 9
pkg=/root/xenix/deploy.tar.gz
echo '{SHA}  /root/xenix/deploy.tar.gz'|sha256sum -c -
trap 'rm -f "$pkg" otelcol.new otelcol.yaml.new' EXIT
tar -xOzf "$pkg" otelcol >otelcol.new
chmod 755 otelcol.new
echo '{encode("otelcol.yaml")}' | base64 -d >otelcol.yaml.new
chmod 644 otelcol.yaml.new
./otelcol.new validate --config=file:/opt/xenix/otelcol.yaml.new
mv -Tf otelcol.new otelcol
mv -Tf otelcol.yaml.new otelcol.yaml
echo '{encode("xenix-otel.service")}' | base64 -d >/etc/systemd/system/xenix-otel.service
chmod 644 /etc/systemd/system/xenix-otel.service
systemctl daemon-reload
systemctl enable xenix-otel
systemctl restart xenix-otel
curl --retry 5 --retry-connrefused --max-time 10 -fsS -H 'Content-Type: application/json' --data '{{}}' http://127.0.0.1:4318/v1/traces
systemctl is-active xenix-otel""").splitlines()[-1])


if __name__ == "__main__":
    install(Path(sys.argv[1]))
