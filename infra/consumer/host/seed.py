"""Publish versioned settings through the local management API."""

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
import uuid

inventory = json.load(sys.stdin)
if os.environ["AUTH_PUBLIC_ORIGIN"] != "https://" + inventory["api"] + "." + inventory["zone"]:
    raise SystemExit("Wrong deployment target")
policy = inventory["initialRegistration"]
subprocess.run(
    ["runuser", "-u", "xenixowner", "--", "psql", "-X", "-v", "ON_ERROR_STOP=1", "-d", "xenix",
     "-v", "domains=" + ",".join(policy["emailDomains"]), "-v", "single=" + str(policy["singleAccountPerDevice"])],
    text=True, check=True, input="""
    INSERT INTO registration_policy ("singleAccountPerDevice", "emailDomains")
    VALUES (:'single'::boolean, string_to_array(:'domains', ',')) ON CONFLICT DO NOTHING;
    """,
)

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
            print(key, r.status, json.load(r).get("id", ""))
    except urllib.error.HTTPError as e:
        print(key, e.code, json.load(e).get("type"))
        raise SystemExit(1)
