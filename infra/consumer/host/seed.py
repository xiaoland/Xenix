"""Publish versioned settings through the local management API."""

import json
import os
import urllib.error
import urllib.request
import uuid

import sys

inventory = json.load(sys.stdin)
if os.environ["AUTH_PUBLIC_ORIGIN"] != "https://" + inventory["api"] + "." + inventory["zone"]:
    raise SystemExit("Wrong deployment target")
for item in inventory["seeds"]:
    key, endpoint = item["key"], item["endpoint"]
    version, data = item["version"], item["data"]
    req = urllib.request.Request(
        "http://127.0.0.1:8788/v1/admin/" + endpoint,
        method=item["method"],
        data=json.dumps(data).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + os.environ["ADMIN_TOKEN"],
            "Idempotency-Key": str(uuid.uuid5(uuid.NAMESPACE_DNS, f"xenix-{inventory['name']}-seed-{key}-v{version}")),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=6) as r:
            print(key, r.status, bool(json.load(r).get("auditId")))
    except urllib.error.HTTPError as e:
        print(key, e.code, json.load(e).get("error", {}).get("code"))
        raise SystemExit(1)
