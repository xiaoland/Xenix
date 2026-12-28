"""Non-secret inventory. Select a target explicitly, including for local operations."""
import ipaddress
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]


def read(name):
    if not re.fullmatch(r"[a-z][a-z0-9-]*", name):
        raise ValueError("Select a deployment with XENIX_TARGET")
    cfg = json.loads((ROOT / "targets" / (name + ".json")).read_text(encoding="utf-8"))
    if cfg["name"] != name or not re.fullmatch(r"/opt/[a-z0-9-]+", cfg["readerDir"]):
        raise ValueError("Invalid deployment name or reader installation directory")
    for key in ("api", "gateway", "zone", "function", "region", "rolePrefix", "providerKey", "githubEnvironment"):
        if not re.fullmatch(r"[a-zA-Z0-9.-]+", cfg[key]):
            raise ValueError("Invalid deployment field " + key)
    ipaddress.ip_network(cfg["network"] + ".0.0/16")
    if urlparse(cfg["mail"]).scheme != "https" or not urlparse(cfg["mail"]).hostname:
        raise ValueError("An HTTPS mail worker is required")
    if not cfg["rehearsal"] and ({"MAILBOX_FILE", "MAILBOX_DOMAIN", "SMS_RECIPIENT_NAMESPACE"} & cfg["delivery"].keys()):
        raise ValueError("Test-only delivery controls require a rehearsal target")
    mailbox = cfg["delivery"].get("MAILBOX_FILE")
    if mailbox and not re.fullmatch(r"/run/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+", mailbox):
        raise ValueError("Expected a transient service inbox")
    return cfg


target = read(os.environ.get("XENIX_TARGET", ""))
name = target["name"]
region = target["region"]
api_domain = target["api"] + "." + target["zone"]
gateway_domain = target["gateway"] + "." + target["zone"]
api = "https://" + api_domain
gateway = "https://" + gateway_domain


def render(path):
    data = path.read_text(encoding="utf-8")
    for marker, value in (("API_DOMAIN", api_domain), ("READER_DIR", target["readerDir"]),
                          ("NETWORK", target["network"]), ("REGION", region), ("NAME", name)):
        data = data.replace("@@" + marker + "@@", value)
    if "@@" in data:
        raise ValueError("Unresolved target template " + path.name)
    return data.encode()


def settings():
    role = target["rolePrefix"] + "Sms"
    values = dict(target["delivery"], XENIX_ENVIRONMENT=name, AUTH_PUBLIC_ORIGIN=api,
                  EMAIL_PROVIDER="worker", EMAIL_WORKER_URL=target["mail"],
                  SMS_PROVIDER="pnvs", PNVS_ROLE=role, BILLING_ROLE=role)
    if any(not re.fullmatch(r"[A-Z_]+", key) or re.search(r"[\s'\x22\\]", value) for key, value in values.items()):
        raise ValueError("Invalid runtime configuration")
    return values


if __name__ == "__main__":
    print({"api": api, "gateway": gateway, "certificate": gateway_domain, "name": name}[sys.argv[1]])
