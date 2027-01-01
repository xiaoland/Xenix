"""Build the public catalog and authenticated gateway snapshot from the same routing policy."""
import base64
import json
import re
import secrets
import subprocess
import uuid
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

directory = Path(__file__).resolve().parents[1]


def prepare(config, load, key):
    routes = [config["chat"], *config.get("alternatives", [])]
    choices = []
    for route in routes:
        if "label" in route:
            display = route.pop("display")
            choices.append({"label": route["label"], "model": route["model"], "icon": display["icon"],
                            "priceLevel": display["priceLevel"], "description": display["description"]})
    for route in [*routes, config["embedding"], *(config[k] for k in ("transcription", "title") if k in config) ]:
        resolve(route, load)
        for source in route.get("pool", []):
            resolve(source, load)
    config["revision"] = uuid.uuid4().hex
    catalog = {"chatModels": [choice["label"] for choice in choices], "choices": choices,
               "chatContextWindow": min(route["limits"]["context"] for route in routes)}
    catalog.update(transcription="transcription" in config, title="title" in config)
    if "limits" not in config["embedding"]:
        raise ValueError("Missing embedding limits")
    return seal(config, catalog, key)


def resolve(route, load):
    if route.get("apiKey") or route.get("baseUrl"):
        raise ValueError("Only references to protected provider files are allowed")
    for field, original in [("apiKey", "bailian"), ("baseUrl", "model-base")]:
        ref = route.pop(field + "File")
        if ref != original and not re.fullmatch(r"provider-[a-z0-9-]+-" + field, ref):
            raise ValueError("Invalid provider file reference")
        route[field] = load(ref)


def seal(config, catalog, key):
    raw = json.dumps(config, separators=(",", ":"), allow_nan=False).encode()
    check = """import { chatModelOption, runtimeConfig } from './dist/services/gateway-pricing.mjs'
import { readFileSync } from 'node:fs'
const { config, choices } = JSON.parse(readFileSync(0, 'utf8'))
if (!runtimeConfig.safeParse(config).success || !chatModelOption.array().safeParse(choices).success) process.exit(2)
"""
    result = subprocess.run(
        ["node", "--input-type=module", "-e", check], cwd=directory.parents[1] / "backend",
        input=json.dumps(dict(config=config, choices=catalog['choices'])).encode(),
    )
    if result.returncode:
        raise ValueError("Invalid gateway policy or missing validation bundle")
    nonce = secrets.token_bytes(12)
    blob = json.dumps(base64.b64encode(nonce + AESGCM(key).encrypt(nonce, raw, None)).decode())
    if len(blob) > 13000:
        raise ValueError("Configuration exceeds the transport limit")
    return config["revision"], blob, json.dumps(catalog)
