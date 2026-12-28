"""Use the same source set when planning CD and comparing a desktop candidate with live services."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.request import urlopen

from await_workflow import wait

INPUTS = (
    "backend/src", "backend/drizzle", "backend/package.json", "backend/pnpm-lock.yaml",
    "backend/tsconfig.json", "backend/scripts/bundle.mjs", "analytics/consumer.sql",
    "infra/consumer/host", "infra/consumer/jinshuju/poll", "infra/consumer/jinshuju/browser.mjs",
    "infra/consumer/jinshuju/reader-policy.mjs", "infra/consumer/jinshuju/xenix-jsj-viewer.service",
    "infra/consumer/gateway-runtime.json", "infra/consumer/ops/fc_release.py",
    "infra/consumer/ops/deploy.py", "infra/consumer/ops/release_journal.py", "infra/consumer/ops/target.py", "infra/consumer/targets",
)


def changed(base, head="HEAD"):
    return bool(subprocess.check_output(["git", "diff", "--name-only", base, head, "--", *INPUTS]))


def revision(service):
    origin = subprocess.check_output([sys.executable, "infra/consumer/ops/target.py", service], text=True).strip()
    with urlopen(origin + "/healthz", timeout=15) as response:
        sha = response.headers.get("X-Xenix-Revision", "")
    if not re.fullmatch("[a-f0-9]{16}", sha):
        raise SystemExit("Missing deployment revision for " + service)
    return sha


def main(mode):
    if mode == "plan":
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        deploy = os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch" or changed(event["before"])
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print("deploy=" + str(deploy).lower(), file=output)
        return
    if mode == "wait":
        if changed(revision("api")):
            os.environ["CANDIDATE"] = subprocess.check_output(
                ["git", "log", "--first-parent", "-1", "--format=%H", "--", *INPUTS], text=True
            ).strip()
            wait("consumer-backend-cd.yml")
        return
    if mode != "verify" or os.environ["REQUESTED"] != os.environ["GITHUB_SHA"]:
        raise SystemExit("Expected the requested candidate")
    server = revision("api")
    if server != revision("gateway") or changed(server):
        raise SystemExit("The running services do not match the requested candidate")
    print("Verified deployed service inputs", server)


if __name__ == "__main__":
    main(sys.argv[1])
