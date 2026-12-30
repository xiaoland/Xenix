"""Summarize real requests, including failed attempts, from this job's log and disposable DB."""
from collections import defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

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
        elif line.startswith(("WARNING ", "ERROR ")) and "xenix." in line:
            steps.append(line)
        elif line.startswith('{'):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("event") == "xenix.proxy" and event.get("requestId") not in (None, "", "-"):
                event["traceId"] = sha256(event["requestId"].encode()).hexdigest()[:32]
            if event.get("event") in ("xenix.gateway", "xenix.backend", "xenix.agentgateway", "xenix.proxy"):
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


def measurements(log, ledger):
    rows = [json.loads(line) for line in ledger.splitlines()]
    samples = defaultdict(list)
    for line in log.splitlines():
        if not line.startswith('{'):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("event") not in ("xenix.gateway", "xenix.backend"):
            continue
        stage = event.get("stage")
        if stage == "http.server":
            stage = event["surface"] + ".http"
        elif stage == "voice" and event.get("speech"):
            step = event["speech"]["step"]
            if step == "finished" and event["speech"].get("error"):
                step = "failed"
            stage = f"voice.{step}"
        elif event.get("step") == "first_output":
            stage = "first_output"
        elif stage not in ("auth.challenge", "ledger.reserve", "ledger.settle", "gateway.upstream"):
            continue
        samples[stage].append(event["durationMs"])
    values = {"账本请求数": len(rows), "积分消耗": round(sum(float(r["charged"] or 0) for r in rows), 6)}
    for key, times in sorted(samples.items()):
        values[key + " 均值 (ms)"] = round(sum(times) / len(times), 2)
        values[key + " 次数"] = len(times)
    return values


def previous():
    # Only CI reads these measurement reports. No build files or deployment credentials.
    repo = os.environ["GITHUB_REPOSITORY"]
    items = json.loads(subprocess.check_output([
        "gh", "api", f"repos/{repo}/actions/artifacts?name=journey-metrics&per_page=20",
    ], timeout=15))["artifacts"]
    for item in items:
        run = item["workflow_run"]
        if item["expired"] or run["head_branch"] != os.environ["GITHUB_REF_NAME"] or str(run["id"]) == os.environ["GITHUB_RUN_ID"]:
            continue
        with TemporaryDirectory() as folder:
            subprocess.run(["gh", "run", "download", str(run["id"]), "-n", "journey-metrics", "-D", folder],
                           check=True, timeout=30)
            entry = json.loads((Path(folder) / "journey-metrics.json").read_text())
            if entry["outcome"] == "success":
                return entry
    return None


def comparison(values, baseline):
    old = baseline["values"] if baseline else {}
    label = baseline["revision"][:8] if baseline else "暂无成功基线"
    yield "### 实测指标"
    yield ""
    yield f"| 指标 | 本次 | {label} |"
    yield "|---|---:|---:|"
    for name in sorted(values.keys() | old.keys()):
        yield f"| {name} | {values.get(name, '—')} | {old.get(name, '—')} |"
    yield ""


if __name__ == "__main__":
    log = Path(os.environ["RUNNER_TEMP"]) / "journey.log"
    ledger = subprocess.run(["psql", "-XAt", os.environ["JOURNEY_DATABASE_URL"], "-c", SQL], text=True,
                            stdout=subprocess.PIPE)
    text = log.read_text(errors="replace") if log.exists() else ""
    values = measurements(text, ledger.stdout)
    entry = dict(revision=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(), values=values, outcome=os.environ["JOURNEY_OUTCOME"])
    (log.parent / "journey-metrics.json").write_text(json.dumps(entry, ensure_ascii=False))
    try:
        baseline = previous()
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        print("::warning::历史指标无法读取，保留本次报告", exc)
        baseline = None
    report = "\n".join([*comparison(values, baseline), *timeline(text, ledger.stdout)]) + "\n"
    if ledger.returncode:
        report += "\n**无法读取临时账本，详见作业日志。**\n"
    print(report)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
        output.write(report)
    raise SystemExit(ledger.returncode)
