"""Look up a request in FC logs and the existing OTLP collector by the same trace ID."""
import argparse
import getpass
import hashlib
import json
import re
import subprocess
import time

from target import region, target


def gateway_events(key, hours):
    spec = target["fc"]
    now = int(time.time())
    query = {"from": now - hours * 3600, "to": now + 1, "query": key, "line": 100}
    response = subprocess.run([
        "aliyun", "sls", "POST", f"/logstores/{spec['logStore']}/logs", "--project", spec["logProject"],
        "--logstore", spec["logStore"], "--region", region, "--header", "Content-Type=application/json",
        "--body", json.dumps(query),
    ], capture_output=True, check=True, timeout=30)
    data = json.loads(response.stdout)
    if data["meta"]["progress"] != "Complete" or len(data["data"]) >= query["line"]:
        raise RuntimeError("Incomplete search")
    return [event for row in data["data"] for event in extract(row, key)]


def extract(row, key):
    # FC can merge stdout from several concurrent requests in one Logstore message.
    for text in row.get("message", "").splitlines():
        if key not in text or "xenix.gateway" not in text:
            continue
        try:
            event, _ = json.JSONDecoder().raw_decode(text[text.index("{"):])
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("event") != "xenix.gateway" or event.get("traceId") != key:
            continue
        if (event.get("stage") in ("reserve", "upstream", "provider-receipt", "settle", "failed")
                and isinstance(event.get("status"), int) and isinstance(event.get("durationMs"), int)
                and re.fullmatch("[a-f0-9]{16}", str(event.get("revision")))):
            yield {field: event[field] for field in ("revision", "stage", "status", "durationMs")}


def host_events(key):
    if not re.fullmatch("[0-9a-f]{32}", key):
        raise ValueError("Expected a trace ID")
    from delivery import command

    # Cloud Assistant records its command and its output. Only send a digest and return summary fields.
    return json.loads(command("""python3 - <<'PY'
import json, pathlib, re
events = []
for path in pathlib.Path("/var/lib/xenix-otel").glob("traces*.jsonl"):
    for line in path.open():
        if "%s" not in line:
            continue
        for resource in json.loads(line)["resourceSpans"]:
            for scope in resource["scopeSpans"]:
                for span in scope["spans"]:
                    if span["traceId"] != "%s":
                        continue
                    attrs = {a["key"]: a["value"].get("stringValue", "") for a in
                             resource["resource"]["attributes"] + span.get("attributes", [])}
                    event = dict(stage=span["name"], revision=attrs["service.version"],
                                 result=attrs.get("xenix.result", "-"))
                    if all(re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", v) for v in event.values()):
                        events.append((int(span["startTimeUnixNano"]), event))
print(json.dumps([e for _,e in sorted(events, key=lambda t: t[0])][-50:]))
PY""" % (key, key)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace-id", help="32 hex characters from OTLP or the gateway")
    parser.add_argument("--hours", type=int, default=24, help="FC log search window")
    args = parser.parse_args()
    key = args.trace_id
    if key is None:
        request = getpass.getpass("请求、订单或登录挑战编号（本机计算摘要）: ").strip()
        if not request:
            parser.error("Missing ID")
        key = hashlib.sha256(request.encode()).hexdigest()[:32]
    if not re.fullmatch("[0-9a-f]{32}", key) or args.hours < 1:
        parser.error("Expected a trace ID and a positive search window")
    print("traceId", key)
    incomplete = False
    for source, lookup in (("FC", lambda: gateway_events(key, args.hours)), ("OTLP", lambda: host_events(key))):
        try:
            print(source, json.dumps(lookup()))
        except (Exception, SystemExit) as exc:
            print(source, "lookup failed", type(exc).__name__)
            incomplete = True
    return int(incomplete)


if __name__ == "__main__":
    raise SystemExit(main())
