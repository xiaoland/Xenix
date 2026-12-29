"""Summarize real requests, including failed attempts, from this job's log and disposable DB."""
from collections import defaultdict
import json
import os
from pathlib import Path
import subprocess

SQL = """
SELECT json_strip_nulls(row_to_json(r)) FROM (
  SELECT "requestId", substr(encode(sha256(convert_to("requestId", 'UTF8')), 'hex'), 1, 32) AS "traceId",
         operation, model, "acceptedAt", "finishedAt", state, outcome, held, charged, "billingBasis",
         "inputTokens", "outputTokens", "audioSeconds", provider, "providerRequestId", "providerCost"
  FROM ai_requests ORDER BY "acceptedAt"
) r
"""


def timeline(log, ledger):
    events = defaultdict(list)
    steps = []
    for line in log.splitlines():
        if line.startswith(("JOURNEY ", "XENIX-VOICE ")):
            steps.append(line)
        elif line.startswith('{'):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get("event") in ("xenix.gateway", "xenix.backend", "xenix.agentgateway"):
                events[event.get("traceId")].append(event)
    yield "## 消费版桌面流程"
    yield ""
    for step in steps:
        yield "    " + step
    yield ""
    yield "### 服务事件与账务"
    yield ""
    for line in ledger.splitlines():
        row = json.loads(line)
        yield "    " + line
        for event in events.pop(row["traceId"], []):
            yield "      " + json.dumps(event, ensure_ascii=False)
    # Failed handshakes and failed admissions can lack a ledger entry.
    for group in events.values():
        for event in group:
            yield "    " + json.dumps(event, ensure_ascii=False)


if __name__ == "__main__":
    log = Path(os.environ["RUNNER_TEMP"]) / "journey.log"
    ledger = subprocess.run(["psql", "-XAt", os.environ["JOURNEY_DATABASE_URL"], "-c", SQL], text=True,
                            stdout=subprocess.PIPE)
    report = "\n".join(timeline(log.read_text(errors="replace") if log.exists() else "", ledger.stdout)) + "\n"
    if ledger.returncode:
        report += "\n**无法读取临时账本，详见作业日志。**\n"
    print(report)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
        output.write(report)
    raise SystemExit(ledger.returncode)
