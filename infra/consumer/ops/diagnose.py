"""Look up a request in both SLS log stores by the same trace ID."""
import argparse
import getpass
import hashlib
import json
import re
import subprocess
import time

from target import region, target


def search(key, hours, store):
    spec = target["fc"]
    now = int(time.time())
    query = {"from": now - hours * 3600, "to": now + 1, "query": key, "line": 100}
    response = subprocess.run([
        "aliyun", "sls", "POST", f"/logstores/{store}/logs", "--project", spec["logProject"],
        "--logstore", store, "--region", region, "--header", "Content-Type=application/json",
        "--body", json.dumps(query),
    ], capture_output=True, check=True, timeout=30)
    data = json.loads(response.stdout)
    if data["meta"]["progress"] != "Complete" or len(data["data"]) >= query["line"]:
        raise RuntimeError(f"Incomplete search in {store}, {len(data['data'])} rows over {hours}h, {data['meta']}")
    return data["data"]


def gateway_events(key, hours):
    rows = search(key, hours, target["fc"]["logStore"])
    return [event for row in rows for event in extract(row, key)]


def extract(row, key):
    # FC can merge stdout from several concurrent requests in one Logstore message.
    for text in row.get("message", "").splitlines():
        if key not in text or "xenix.gateway" not in text:
            continue
        try:
            event, _ = json.JSONDecoder().raw_decode(text[text.index("{"):])
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("event") != "xenix.gateway" or key not in (event.get("traceId"), event.get("otelTraceId")):
            continue
        yield {name: value for name, value in event.items() if name not in ("event", "traceId")}


def backend_events(key, hours):
    rows = search(key, hours, target["operations"]["logStore"])
    # Retry after a partial batch can send the same span twice.
    events = {}
    for row in sorted(rows, key=lambda r: int(r.get("__time__", 0))):
        if key not in (row.get("traceId"), row.get("otelTraceId")):
            continue
        if row.get("signal") == "log":
            # An offline failure may never have reached a server or had a parent span.
            identity = ("log", len(events))
        elif row.get("spanId"):
            identity = (row.get("origin"), row.get("otelTraceId"), row["spanId"])
        else:
            continue
        summary = {name: row.get(name, "-") for name in ("stage", "revision", "result", "credits", "durationMs")}
        summary.update({field: row[field] for field in ("signal", "severity", "platform", "build", "model", "httpStatus", "turn", "method", "route", "surface", "origin", "otelTraceId", "parentSpanId", "spanId") if field in row})
        if "detail" in row:
            try:
                summary["detail"] = json.loads(row["detail"])
            except ValueError:
                summary["detail"] = row["detail"]
        if "__time__" in row:
            summary["at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(row["__time__"])))
        events[identity] = summary
    return list(events.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace-id", help="32 hex characters from OTLP or the gateway")
    parser.add_argument("--hours", type=int, default=24, help="SLS log search window")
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
    for source, lookup in (("FC", lambda: gateway_events(key, args.hours)), ("Backend SLS", lambda: backend_events(key, args.hours))):
        try:
            print(source, json.dumps(lookup(), indent=2, ensure_ascii=False))
        except (Exception, SystemExit) as exc:
            print(source, "lookup failed", type(exc).__name__, str(exc))
            if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
                print(exc.stderr.decode(errors="replace"))
            incomplete = True
    return int(incomplete)


if __name__ == "__main__":
    raise SystemExit(main())
