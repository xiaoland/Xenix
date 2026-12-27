import base64
import json
import pathlib
import subprocess
import sys
import time
import uuid

keys = pathlib.Path.home() / ".local/state/xenix/terraform/staging"
instance = json.loads((keys / "cloud/outputs.json").read_text())["instance"]["value"]
reg = "cn-shenzhen"


def ecs(operation, *args):
    p = subprocess.run(
        ["aliyun", "ecs", operation, "--RegionId", reg, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    if p.returncode:
        try:
            print("CLI error", json.loads(p.stderr)["error_code"], file=sys.stderr)
        except (ValueError, KeyError, TypeError):
            print("cli failed", operation, file=sys.stderr)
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
        "xenix-staging-ops",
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
                    print(r.get("ErrorCode"), r.get("InvokeRecordStatus"), file=sys.stderr)
                return base64.b64decode(r["Output"]).decode("utf-8", "replace"), r.get("ExitCode", 1)
        time.sleep(1.35)
    raise TimeoutError("RunCommand pending: " + i)


if __name__ == "__main__":
    # Never put credentials in commands. Cloud Assistant records their text and output.
    script = sys.stdin.read()
    if not script.strip():
        raise SystemExit("Expected a staging maintenance script on stdin")
    result, code = read(run(script, 230), 245)
    sys.stdout.write(result)
    raise SystemExit(code)
