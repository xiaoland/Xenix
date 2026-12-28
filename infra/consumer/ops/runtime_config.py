"""Validate and atomically publish a sealed routing and price snapshot without redeploying FC."""
from target import target as inventory

import argparse
import base64
import json
import os
import re
import secrets
import subprocess
import uuid
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from delivery import command, priv

directory = Path(__file__).resolve().parents[1]


def prepare(config_file):
    config = json.loads(config_file.read_text())
    routes = [config["chat"], *config.get("alternatives", [])]
    labels = [route["label"] for route in routes if route.get("label")]
    for route in [*routes, config["embedding"], *(config[k] for k in ("transcription", "title") if k in config) ]:
        resolve(route)
        for source in route.get("pool", []):
            resolve(source)
    config["revision"] = uuid.uuid4().hex
    catalog = {"chatModels": labels, "chatContextWindow": min(route["limits"]["context"] for route in routes)}
    catalog.update(transcription="transcription" in config, title="title" in config)
    if "limits" not in config["embedding"]:
        raise ValueError("Missing embedding limits")
    return seal(config, catalog)


def resolve(route):
    if route.get("apiKey") or route.get("baseUrl"):
        raise ValueError("Only references to protected provider files are allowed")
    for field, original in [("apiKey", "bailian"), ("baseUrl", "model-base")]:
        ref = route.pop(field + "File")
        if ref != original and not re.fullmatch(r"provider-[a-z0-9-]+-" + field, ref):
            raise ValueError("Invalid provider file reference")
        if ref == "provider-deepseek-apiKey" and field == "apiKey":
            target = Path.home() / ".local/state/xenix/providers/deepseek" / inventory["providerKey"]
            route[field] = target.read_text().strip()
        else:
            route[field] = (priv / ref).read_text().strip()


def seal(config, catalog):
    raw = json.dumps(config, separators=(",", ":"), allow_nan=False).encode()
    check = """import { runtimeConfig } from './dist/services/gateway-pricing.mjs'
import { readFileSync } from 'node:fs'
if (!runtimeConfig.safeParse(JSON.parse(readFileSync(0, 'utf8'))).success) process.exit(2)
"""
    result = subprocess.run(
        ["node", "--input-type=module", "-e", check], cwd=directory.parents[1] / "backend", input=raw
    )
    if result.returncode:
        raise ValueError("Invalid gateway policy or missing validation bundle")
    key = (priv / "config-key").read_bytes()
    nonce = secrets.token_bytes(12)
    blob = json.dumps(base64.b64encode(nonce + AESGCM(key).encrypt(nonce, raw, None)).decode())
    if len(blob) > 13000:
        raise ValueError("Configuration exceeds the transport limit")
    return config["revision"], blob, json.dumps(catalog)


def publish(config_file):
    revision, blob, catalog = prepare(config_file)
    # Cloud Assistant records the command. Only authenticated ciphertext may cross this boundary.
    result = command(f"""set -eu
cd /opt/xenix
umask 077
tmp=$(mktemp .gateway.XXXXXX)
trap 'rm -f -- "$tmp" "$tmp.catalog"' EXIT
printf '%s' '{catalog}' > "$tmp.catalog"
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
