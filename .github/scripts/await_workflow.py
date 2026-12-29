"""Wait for the matching workflow on this revision. Never fetch code or packages from the run."""
import json
import os
import subprocess
import sys
import time


def select(runs, *, path, repository, branch, sha, event):
    matches = [run for run in runs if run["path"] == path and run["event"] == event
               and run["head_branch"] == branch and run["head_sha"] == sha
               and (run.get("head_repository") or {}).get("full_name", "").lower() == repository.lower()]
    return max(matches, key=lambda run: run["id"], default=None)


def wait(workflow):
    repo = os.environ["GITHUB_REPOSITORY"]
    sha = os.environ.get("CANDIDATE") or os.environ["GITHUB_SHA"]
    branch = os.environ.get("CANDIDATE_BRANCH") or os.environ["GITHUB_REF_NAME"]
    event = os.environ.get("CHECK_EVENT", "push")
    path = f".github/workflows/{workflow}"
    url = f"repos/{repo}/actions/runs?event={event}&head_sha={sha}&per_page=100"
    for attempt in range(24):
        runs = json.loads(subprocess.check_output(["gh", "api", url]))["workflow_runs"]
        run = select(runs, path=path, repository=repo, branch=branch, sha=sha, event=event)
        if run:
            print(f"Checking {run['html_url']} at {sha}", flush=True)
            if run["status"] == "completed":
                if run["conclusion"] != "success":
                    raise SystemExit(f"{workflow} finished with {run['conclusion']}")
                return
            subprocess.run(["gh", "run", "watch", str(run["id"]), "--repo", repo,
                            "--interval", "20", "--exit-status"], check=True)
            return
        time.sleep(5)
    raise SystemExit(f"No {event} run for {path} at {branch} {sha}")


if __name__ == "__main__":
    if not sys.argv[1:]:
        raise SystemExit("Expected one or more workflow filenames")
    for workflow in sys.argv[1:]:
        wait(workflow)
