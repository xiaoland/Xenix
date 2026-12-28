"""Measure synthetic SSE latency at the public gateway. Each sample calls a paid model."""

import json
import time
import uuid
from urllib.request import Request, urlopen

from fc import c, fn, m
from fc_release import ALIAS
from smoke import AI, call, check, login


def active():
    req = m.ListInstancesRequest(qualifier=ALIAS, with_all_active=True)
    return len(c.list_instances(fn, req).body.instances or [])


def sample(token, jwt):
    rid = str(uuid.uuid4())
    req = Request(
        AI + "/v1/chat/completions",
        json.dumps(
            {
                "model": "chat",
                "messages": [{"role": "user", "content": "Write the numbers 1 to 40, separated by spaces."}],
                "max_tokens": 96,
                "stream": True,
            }
        ).encode(),
        {"Content-Type": "application/json", "Authorization": "Bearer " + jwt, "X-Request-ID": rid},
    )
    before = active()
    start = time.monotonic()
    first = done = None
    with urlopen(req, timeout=110) as response:
        for line in response:
            if not line.startswith(b"data:"):
                continue
            value = line[5:].strip()
            if value == b"[DONE]":
                done = time.monotonic() - start
                break
            if first is None and any(choice["delta"].get("content") for choice in json.loads(value)["choices"]):
                first = time.monotonic() - start
    check(first and done and first < done, "SSE delivery")
    receipt = call("/v1/ai/requests/" + rid, token=token)
    check(receipt["state"] == "settled", "settlement")
    print(f"active_before={before} first_content={first:.3f}s done={done:.3f}s charged={receipt['charged']}")


if __name__ == "__main__":
    session = login()
    try:
        jwt = call("/v1/me", token=session)["gatewayAccess"]["jwt"]
        for _ in range(3):
            sample(session, jwt)
    finally:
        call("/v1/auth/session", method="DELETE", token=session, expected=204)
