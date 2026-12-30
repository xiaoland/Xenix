"""Restore from a clean build of a reviewed revision, using private infrastructure state."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from locations import tools_dir
from target import target

ROOT = Path(__file__).resolve().parents[3]


def output(*args):
    return subprocess.check_output(args, cwd=ROOT)


def recover(run_id: int, provision: bool):
    if output("git", "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("Use a clean checkout of the reviewed revision")
    head = output("git", "rev-parse", "HEAD").decode().strip()
    repository = "xiaoland/Xenix"
    run = json.loads(output("gh", "api", f"repos/{repository}/actions/runs/{run_id}"))
    if (run["path"] != ".github/workflows/consumer-backend-ci.yml" or run["head_sha"] != head
            or run["conclusion"] != "success" or run["head_branch"] != target["branch"]
            or run["event"] not in {"pull_request", "push", "workflow_dispatch"} or run["head_repository"]["full_name"].lower() != repository.lower()):
        raise ValueError("Expected successful backend CI on this revision")
    jobs = json.loads(output("gh", "api", f"repos/{repository}/actions/runs/{run_id}/jobs"))["jobs"]
    if not any(j["name"] == "Consumer backend checks" and j["conclusion"] == "success" for j in jobs):
        raise ValueError("Recovery requires backend checks, not a journey-only run")
    tools = tools_dir()
    work = tools / "tmp"
    work.mkdir(parents=True, exist_ok=True)
    os.environ["XENIX_DEPLOY_TOOLS"] = str(tools)
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        stage = Path(tmp)
        subprocess.run(["tar", "-xf", "-", "-C", stage], check=True,
                       input=output("git", "archive", head, "backend", "infra/consumer", "analytics"))
        env = dict(os.environ, GITHUB_SHA=head)
        subprocess.run(["pnpm", "install", "--frozen-lockfile"], cwd=stage / "backend", env=env, check=True)
        subprocess.run(["node", "scripts/bundle.mjs"], cwd=stage / "backend", env=env, check=True)
        subprocess.run(["bash", "infra/consumer/ops/release.sh", "check"], cwd=stage, check=True)
        if provision:
            # Infrastructure recovery includes credentials and configuration. Routine CD only replaces code.
            with (stage / "infra/consumer/host/prepare.sh").open("rb") as prepare:
                subprocess.run([tools / "venv/bin/python", "-B", "infra/consumer/ops/remote.py"],
                               stdin=prepare, cwd=stage, check=True)
            for name in ("runtime_config", "host", "gateway"):
                subprocess.run([tools / "venv/bin/python", "-B", f"infra/consumer/ops/{name}.py"],
                               cwd=stage, check=True)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", type=int)
    parser.add_argument("--provision", action="store_true",
                        help="Restore host and FC including secrets and routing from the private state")
    args = parser.parse_args()
    recover(args.run_id, args.provision)
