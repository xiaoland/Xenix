"""Promote only a reviewed local revision's successful GitHub Actions artifact to the configured target."""

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile

from locations import tools_dir
from target import target

ROOT = Path(__file__).resolve().parents[3]
REPO = "xiaoland/Xenix"
WORKFLOW = ".github/workflows/consumer-backend-ci.yml"
FILES = {name + ".mjs" for name in ("server", "migrate", "review", "edge", "gateway-pricing", "jinshuju-reader")}


def output(*args):
    return subprocess.check_output(args, cwd=ROOT)


def github(path):
    return json.loads(output("gh", "api", f"repos/{REPO}/actions/{path}"))


def validate(archive, digest, tree):
    if "sha256:" + hashlib.sha256(archive).hexdigest() != digest:
        raise ValueError("GitHub artifact digest mismatch")
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        names = FILES | {"source-tree", "SHA256SUMS"}
        if len(bundle.namelist()) != len(names) or set(bundle.namelist()) != names:
            raise ValueError("Unexpected artifact contents")
        if bundle.read("source-tree").decode().strip() != tree:
            raise ValueError("The tested source differs from this checkout")
        body = {name: bundle.read(name) for name in FILES | {"source-tree"}}
        checks = {hashlib.sha256(data).hexdigest() + "  " + name for name, data in body.items()}
        if checks != set(bundle.read("SHA256SUMS").decode().splitlines()):
            raise ValueError("Service checksum mismatch")
        return {key: body[key] for key in FILES}


def promote(run_id: int, provision: bool):
    if output("git", "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("Use a clean checkout of the reviewed revision")
    head = output("git", "rev-parse", "HEAD").decode().strip()
    tree = output("git", "rev-parse", "HEAD^{tree}").decode().strip()
    run = github(f"runs/{run_id}")
    if (run["path"] != WORKFLOW or run["head_sha"] != head or run["conclusion"] != "success"
            or run["head_branch"] != target["branch"] or run["event"] not in ("push", "workflow_dispatch")
            or run["head_repository"]["full_name"].lower() != REPO.lower()):
        raise ValueError("Expected successful backend CI on the current commit")
    items = github(f"runs/{run_id}/artifacts")["artifacts"]
    item, = [x for x in items if x["name"] == "xenix-services" and not x["expired"]]
    payload = output("gh", "api", f"repos/{REPO}/actions/artifacts/{item['id']}/zip")
    files = validate(payload, item["digest"], tree)
    print("Verified artifact", run_id, head, item["digest"], flush=True)
    tools = tools_dir()
    work = tools / "tmp"
    work.mkdir(parents=True, exist_ok=True)
    os.environ["XENIX_DEPLOY_TOOLS"] = str(tools)
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        stage = Path(tmp)
        # Run from a clean export of the pinned tree, without reading local builds or ignored files.
        subprocess.run(["tar", "-xf", "-", "-C", stage], check=True,
                       input=output("git", "archive", "HEAD", "backend/drizzle", "infra/consumer", "analytics"))
        dest = stage / "backend/dist/services"
        dest.mkdir(parents=True)
        for name, content in files.items():
            (dest / name).write_bytes(content)
        subprocess.run(["bash", "infra/consumer/ops/release.sh", "check"], cwd=stage, check=True)
        if provision:
            # Infrastructure recovery includes credentials and configuration. Routine CD only replaces code.
            for name in ("host", "gateway", "runtime_config", "smoke"):
                subprocess.run([tools / "venv/bin/python", "-B", f"infra/consumer/ops/{name}.py"],
                               cwd=stage, check=True)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", type=int)
    parser.add_argument("--provision", action="store_true",
                        help="Restore host and FC including secrets and routing from the private state")
    args = parser.parse_args()
    promote(args.run_id, args.provision)
