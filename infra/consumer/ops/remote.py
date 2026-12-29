from target import name, region as reg, api_domain
import base64
import json
import subprocess
import sys
import time
import uuid
from diagnostics import clean

from locations import state as keys

instance = json.loads((keys / "cloud/outputs.json").read_text())["instance"]["value"]


def ecs(operation, *args):
    p = subprocess.run(
        ["aliyun", "ecs", operation, "--RegionId", reg, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    if p.returncode:
        try:
            error = json.loads(p.stderr)
            print(operation, clean(str({k: error[k] for k in ("error_code", "error_message", "message", "request_id", "status_code") if k in error})), file=sys.stderr)
        except ValueError:
            print(operation, clean(p.stderr.decode(errors="replace")), file=sys.stderr)
        sys.exit(1)
    return json.loads(p.stdout)


def run(command, timeout=120):
    b = "#!/bin/bash\nset -eu -o pipefail\numask 077\n" + command + "\n"
    if len(b.encode()) > 15000:
        raise ValueError("Cloud Assistant command too long")
    return ecs(
        "RunCommand",
        "--InstanceId.1",
        instance,
        "--Type",
        "RunShellScript",
        "--ContentEncoding",
        "PlainText",
        "--CommandContent",
        b,
        "--ClientToken",
        str(uuid.uuid4()),
        "--KeepCommand",
        "false",
        "--Name",
        f"xenix-{name}-ops",
        "--Timeout",
        str(timeout),
    )["InvokeId"]


def read(i, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        rec = ecs("DescribeInvocationResults", "--InvokeId", i, "--InstanceId", instance)
        rs = rec["Invocation"]["InvocationResults"]["InvocationResult"]
        if rs:
            r = rs[0]
            if r["InvokeRecordStatus"] not in ("Running", "Scheduled", "Pending", "Invoking", "Stopping", "Sent"):
                if r["InvocationStatus"] != "Success":
                    print(i, r.get("ErrorCode"), r.get("InvokeRecordStatus"), clean(r.get("ErrorInfo") or ""), file=sys.stderr)
                return base64.b64decode(r["Output"]).decode("utf-8", "replace"), r.get("ExitCode", 1)
        time.sleep(1.35)
    raise TimeoutError("RunCommand pending: " + i)


if __name__ == "__main__":
    # Never put credentials in commands. Cloud Assistant records their text and output.
    script = sys.stdin.read().replace("@@API_DOMAIN@@", api_domain)
    if not script.strip():
        raise SystemExit("Expected a maintenance script on stdin")
    result, code = read(run(script, 230), 245)
    sys.stdout.write(result)
    raise SystemExit(code)
