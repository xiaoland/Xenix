"""Shared release identity, short-lived OSS transfer, and post-deploy verification."""
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import alibabacloud_oss_v2 as oss

from diagnostics import report_error
from release_journal import Journal
from service_inputs import BUILD, ROOT, changed, revision
from target import api as API, region as REGION, target

REPO = "xiaoland/Xenix"
HOST = ROOT / "infra/consumer/host"


def output(*args):
    return subprocess.check_output(args, cwd=ROOT, stderr=subprocess.PIPE)


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def check_checkout(commit):
    require(os.environ.get("GITHUB_REPOSITORY") == REPO and os.environ.get("GITHUB_REF") == "refs/heads/" + target["branch"],
            "Wrong repository or branch")
    event = os.environ.get("GITHUB_EVENT_NAME")
    if event == "pull_request" and os.getenv("GITHUB_EVENT_PATH"):
        pr = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text()).get("pull_request", {})
        require(pr.get("merged") and pr["head"]["ref"] == "automation/versions"
                and pr["head"]["repo"]["full_name"] == REPO and pr["merge_commit_sha"] == commit, "Wrong event")
    else:
        require(event == "workflow_dispatch" and target["rehearsal"], "Wrong event")
    require(output("git", "rev-parse", "HEAD").decode().strip() == commit, "Wrong checkout")
    require(not output("git", "status", "--porcelain", "--untracked-files=no"), "Tracked sources have changed")


def local_bundle(component, commit):
    directory = ROOT / "backend/dist/services"
    names = [entry + ".mjs" for entry in BUILD["entrypoints"][component]]
    files = {name: (directory / name).read_bytes() for name in names}
    identity = f'process.env.XENIX_REVISION="{commit[:16]}";'.encode()
    require(all(data.startswith(identity) for data in files.values()), "Stale or unversioned service bundle")
    return files


def probe(origin, revision):
    for attempt in range(16):
        try:
            with urlopen(origin + "/healthz", timeout=8) as res:
                actual = res.headers.get("X-Xenix-Revision")
                status = json.load(res)["status"]
                ready = actual == revision and status == "ok"
                if not ready:
                    print("Waiting for", origin, revision, "observed", actual, status, file=sys.stderr)
            if ready:
                path = "/v1/me" if origin == API else "/v1/chat/completions"
                req = Request(origin + path, data=None if origin == API else b"{}")
                try:
                    with urlopen(req, timeout=8):
                        raise RuntimeError("Anonymous access was accepted")
                except HTTPError as err:
                    require(err.code == 401, f"Unexpected authentication result {origin}{path} HTTP {err.code}")
                print("Verified", origin, revision, "health + authorization", flush=True)
                return
        except OSError as exc:
            report_error(f"{origin} readiness attempt {attempt + 1}", exc)
        time.sleep(min(attempt + 1, 5))
    raise RuntimeError("Deployment revision or readiness check failed")


class Transfer:
    def __init__(self, component):
        self.bucket = os.environ["DEPLOY_BUCKET"]
        self.prefix = f"actions/{component}/" + secrets.token_hex(16) + "/"
        self.keys = set()
        self.account = os.environ["DEPLOY_ROLE"].split(":")[3]
        self.auth = dict(access_key_id=os.environ["ALIBABA_CLOUD_ACCESS_KEY_ID"],
                    access_key_secret=os.environ["ALIBABA_CLOUD_ACCESS_KEY_SECRET"],
                    security_token=os.environ["ALIBABA_CLOUD_SECURITY_TOKEN"])
        provider = oss.credentials.StaticCredentialsProvider(*self.auth.values())

        def store(internal):
            cfg = oss.config.load_default()
            cfg.region = REGION
            cfg.credentials_provider = provider
            cfg.use_internal_endpoint = internal
            cfg.readwrite_timeout = 180
            return oss.Client(cfg)

        self.store = store(False)
        self.journal = Journal(self.store, self.bucket, component)
        self.vpc = store(True)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        for key in tuple(self.keys):
            self.discard(key)

    def discard(self, key):
        self.store.delete_object(oss.DeleteObjectRequest(bucket=self.bucket, key=key))
        self.keys.discard(key)


    def upload(self, name, body):
        key = self.prefix + name
        self.keys.add(key)
        if len(body) > 6 * 1024 * 1024:
            self.store.uploader().upload_from(oss.PutObjectRequest(bucket=self.bucket, key=key), io.BytesIO(body))
        else:
            self.store.put_object(oss.PutObjectRequest(bucket=self.bucket, key=key, body=body))
        return key

def require_head(commit):
    ref = json.loads(output("gh", "api", f"repos/{REPO}/git/ref/heads/" + target["branch"]))
    require(ref["object"]["sha"] == commit, "A newer target branch revision supersedes this run")


def live_revision(origin, journal):
    try:
        return revision(origin)
    except OSError as exc:
        report_error(f"Checking live revision of {origin}", exc)
        # A broken health endpoint must not prevent a corrective release.
        last = journal.confirmed()
        if not last:
            raise
        return last


def needs_release(component, previous, commit):
    return changed(
        component, previous, commit, name=target["name"]
    )


def report(service, revision):
    print("Verified", service, revision, flush=True)
    if path := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as summary:
            summary.write(f"已核实 {service} 构建 `{revision}`。\n")


def run(publish):
    try:
        commit = os.environ["GITHUB_SHA"]
        require(re.fullmatch("[a-f0-9]{40}", commit), "Invalid Git revision")
        check_checkout(commit)
        require_head(commit)
        publish(commit)
    except Exception as exc:
        report_error("Deployment failed", exc)
        raise SystemExit(1) from None
