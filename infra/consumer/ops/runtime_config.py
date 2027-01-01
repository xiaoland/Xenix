"""Validate and atomically publish a sealed routing and price snapshot without redeploying FC."""
import argparse
import json
import os
import shlex
from pathlib import Path

from delivery import command, priv
from gateway_policy import directory, prepare
from target import target as inventory


def credential(ref):
    if ref == "provider-deepseek-apiKey":
        return (Path.home() / ".local/state/xenix/providers/deepseek" / inventory["providerKey"]).read_text().strip()
    return (priv / ref).read_text().strip()


def publish(config_file):
    revision, blob, catalog = prepare(json.loads(config_file.read_text()), credential, (priv / "config-key").read_bytes())
    # Cloud Assistant records the command. Only authenticated ciphertext may cross this boundary.
    result = command(f"""set -eu
cd /opt/xenix
umask 077
tmp=$(mktemp .gateway.XXXXXX)
trap 'rm -f -- "$tmp" "$tmp.catalog"' EXIT
printf '%s' {shlex.quote(catalog)} > "$tmp.catalog"
chown root:xenix "$tmp.catalog"
chmod 640 "$tmp.catalog"
printf '%s' '{blob}' > "$tmp"
chown root:www-data "$tmp"
chmod 640 "$tmp"
mv -Tf "$tmp" gateway.sealed
mv -Tf "$tmp.catalog" chat-models.json
echo published""")
    if result.strip() != "published":
        raise RuntimeError("Gateway policy was not installed")
    print("gateway revision", revision)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=directory / "gateway.json")
    args = parser.parse_args()
    publish(args.config)
