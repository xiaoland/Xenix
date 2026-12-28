"""Exercise the live services with synthetic input and a short-lived test session."""
from target import api as API, gateway as AI, target

import json
import time
import uuid
from decimal import Decimal
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from test_mail import read_mail

if not target["rehearsal"]:
    raise SystemExit("This probe requires a rehearsal target")
EMAIL = "qa+smoke@" + target["delivery"]["MAILBOX_DOMAIN"]


def check(condition, label):
    if not condition:
        raise SystemExit(f"Failed: {label}")


def call(path, body=None, *, token=None, rid=None, gateway=False, method=None, expected=200):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if rid:
        headers["X-Request-ID"] = rid
    req = Request(
        (AI if gateway else API) + path, None if body is None else json.dumps(body).encode(), headers, method=method
    )
    try:
        response = urlopen(req, timeout=110)
    except HTTPError as exc:
        response = exc
    with response as res:
        check(res.status == expected, f"{path} HTTP {res.status}, expected {expected}")
        if expected in (204, 401, 409):
            return None
        if res.headers.get_content_type() != "text/event-stream":
            return json.load(res, parse_float=Decimal)
        frames = [line[5:].strip() for line in res if line.startswith(b"data:")]
        check(frames and frames[-1] == b"[DONE]", "SSE completion")
        chunks = [json.loads(frame) for frame in frames[:-1]]
        check(any(chunk.get("usage") for chunk in chunks), "SSE usage")
        return [choice["delta"] for chunk in chunks for choice in chunk.get("choices", [])]


def login():
    challenge = call(
        "/v1/auth/challenges", {"purpose": "login", "identity": {"kind": "email", "email": EMAIL}}, expected=201
    )
    mail = read_mail()
    check(mail["subject"] == EMAIL and mail["challengeId"] == challenge["challengeId"], "matching encrypted challenge")
    return call("/v1/auth/challenges/" + challenge["challengeId"] + "/verify", {"code": mail["code"]})["token"]


def exercise(token):
    chat = {"model": "chat", "messages": [{"role": "user", "content": "Reply with OK."}], "max_tokens": 512}
    tool = {"type": "function", "function": {"name": "inspect", "parameters": {"type": "object", "properties": {}}}}
    tools = {
        **chat,
        "stream": True,
        "messages": [{"role": "user", "content": "Call inspect."}],
        "tools": [tool],
        "tool_choice": {"type": "function", "function": {"name": "inspect"}},
    }
    profile = call("/v1/me", token=token)
    check(profile.get("chatContextWindow", 0) > 0, "runtime context window")
    balance = profile["credits"]
    jwt = profile["gatewayAccess"]["jwt"]
    call("/v1/ai/requests/" + str(uuid.uuid4()), token=token, gateway=True, expected=401)
    cases = [("embedding", {"model": "embedding", "input": ["service smoke"]})]
    if profile.get("title"):
        cases.append(("title", {"model": "title", "stream": False,
                     "messages": [{"role": "user", "content": "请给销售周报取一个标题。"}]}))
    for label in profile.get("chatModels") or ["chat"]:
        cases.extend([
            ("chat", {**chat, "model": label}),
            ("stream", {**chat, "model": label, "stream": True}),
            ("tools", {**tools, "model": label}),
        ])
    for name, payload in cases:
        path = "/v1/embeddings" if name == "embedding" else "/v1/chat/completions"
        rid = str(uuid.uuid4())
        start = time.monotonic()
        value = call(path, payload, token=jwt, rid=rid, gateway=True)
        duration = time.monotonic() - start
        if name == "embedding":
            check(len(value["data"][0]["embedding"]) == 1024, name)
        elif name in ("chat", "title"):
            message = value["choices"][0]["message"]
            check(message["content"], name)
            if name == "title":
                check(not message.get("reasoning_content"), "title reasoning disabled")
        elif name == "tools":
            check(
                any(tool["function"].get("name") == "inspect" for d in value for tool in d.get("tool_calls") or []),
                name,
            )
        else:
            check(any(delta.get("content") for delta in value), name)
        status_path = "/v1/ai/requests/" + rid
        receipt = call(status_path, token=token)
        if name == "title":
            check(receipt["operation"] == "title", "title accounted separately")
        check(receipt == call(status_path, token=jwt, gateway=True), "consistent ledger")
        check(
            receipt["state"] == "settled" and receipt["outcome"] == "completed"
            and receipt.get("billingBasis") == "metered" and receipt["charged"] > 0, "metered settlement"
        )
        balance -= receipt["charged"]
        call(path, payload, token=jwt, rid=rid, gateway=True, expected=409)
        check(call("/v1/me", token=token)["credits"] == balance, "charged once")
        print(f"{payload['model']} {name} {duration:.3f}s, settled once, credits={receipt['charged']}")


if __name__ == "__main__":
    call("/healthz")
    call("/healthz", gateway=True)
    call("/v1/me", expected=401)
    session = login()
    try:
        exercise(session)
    finally:
        call("/v1/auth/session", method="DELETE", token=session, expected=204)
        call("/v1/me", token=session, expected=401)
        print("Test session revoked")
