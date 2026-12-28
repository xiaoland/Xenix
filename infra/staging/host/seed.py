"""Publish versioned staging-only settings through the local management API."""

import json
import os
import urllib.error
import urllib.request
import uuid

if os.environ.get("AUTH_PUBLIC_ORIGIN") != "https://xenix-stg.hadream.ltd":
    raise SystemExit("This fixture requires the staging backend")
settings = [
    ("credit-grant-policies", "signup", dict(plan="signup", credits=100, expiresAfterSeconds=1209600)),
    ("catalog/products/credits-100", "pack", dict(kind="pack", name="100 积分", active=False)),
    ("catalog/products/credits-100/quotes", "price", dict(amount=1000, currency="CNY", credits=100, validDays=None)),
]
for endpoint, key, data in settings:
    version = 2 if key == "signup" else 1
    data.update(reason="仅限隔离环境验证用量与账本，未发布商品")
    if key != "pack":
        data.update(
            version=version, effectiveAt="2026-12-27T11:30:00.000Z" if key == "signup" else "2026-12-27T00:00:00.000Z"
        )
    req = urllib.request.Request(
        "http://127.0.0.1:8788/v1/admin/" + endpoint,
        method="PUT" if key == "pack" else "POST",
        data=json.dumps(data).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + os.environ["ADMIN_TOKEN"],
            "Idempotency-Key": str(uuid.uuid5(uuid.NAMESPACE_DNS, f"xenix-staging-seed-{key}-v{version}")),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=6) as r:
            print(key, r.status, bool(json.load(r).get("auditId")))
    except urllib.error.HTTPError as e:
        print(key, e.code, json.load(e).get("error", {}).get("code"))
        raise SystemExit(1)
