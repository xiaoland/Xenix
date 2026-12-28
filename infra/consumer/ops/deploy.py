"""Publish the service bundle built by this deployment from its pinned checkout."""
from target import api as API, gateway as AI, target, region as REGION, render, settings

import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import sys
import subprocess
import tarfile
import time
from datetime import timedelta
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import alibabacloud_oss_v2 as oss
from alibabacloud_ecs20140526 import models as ecs
from alibabacloud_ecs20140526.client import Client as ECS
from alibabacloud_fc20230330 import models as fc
from alibabacloud_fc20230330.client import Client as FC
from alibabacloud_tea_openapi.models import Config

from release_journal import Journal, Release, read_object
from fc_release import FUNCTION, active_version, gateway_input, publish_version, require_route, runtime_layers, switch

ROOT = Path(__file__).resolve().parents[3]
REPO = "xiaoland/Xenix"
FILES = {name + ".mjs" for name in ("server", "migrate", "review", "edge", "gateway-pricing", "jinshuju-reader")}


def output(*args):
    return subprocess.check_output(args, cwd=ROOT, stderr=subprocess.DEVNULL)


HOST = ROOT / "infra/consumer/host"


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def local_bundle(commit):
    require(os.environ.get("GITHUB_REPOSITORY") == REPO and os.environ.get("GITHUB_REF") == "refs/heads/" + target["branch"],
            "Wrong repository or branch")
    require(os.environ.get("GITHUB_EVENT_NAME") in ("push", "workflow_dispatch"), "Wrong event")
    require(output("git", "rev-parse", "HEAD").decode().strip() == commit, "Wrong checkout")
    require(not output("git", "status", "--porcelain", "--untracked-files=no"), "Tracked sources have changed")
    directory = ROOT / "backend/dist/services"
    files = {name: (directory / name).read_bytes() for name in FILES}
    identity = f'process.env.XENIX_REVISION="{commit[:16]}";'.encode()
    require(all(data.startswith(identity) for data in files.values()), "Stale or unversioned service bundle")
    return files


def host_package(commit, files, operation):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        def add(name, data):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))

        add("apply.sh", render(HOST / "apply-ci.sh"))
        add("operation", operation.encode())
        add("release-id", commit[:16].encode())
        if operation == "deploy":
            add("source-commit", commit.encode())
            add("app/source-commit", commit.encode())
            add("app/runtime.env", "".join(k + "=" + v + "\n" for k, v in settings().items()).encode())
            for name in ("poll", "browser.mjs", "reader-policy.mjs", "xenix-jsj-viewer.service"):
                add(name, render(HOST.parent / "jinshuju" / name))
            for name in ("server", "migrate", "review", "jinshuju-reader"):
                add(f"app/dist/{name}.mjs", files[name + ".mjs"])
            for path in sorted((ROOT / "backend/drizzle").rglob("*")):
                if path.suffix in (".json", ".sql") and path.is_file():
                    add("app/" + str(path.relative_to(ROOT / "backend")), path.read_bytes())
            for name in ("xenix.service", "nginx.conf", "install.sh"):
                add(name, render(HOST / name))
            add("analytics.sql", (ROOT / "analytics/consumer.sql").read_bytes())
    return buf.getvalue()


def probe(origin, revision):
    for attempt in range(16):
        try:
            with urlopen(origin + "/healthz", timeout=8) as res:
                ready = res.headers.get("X-Xenix-Revision") == revision and json.load(res)["status"] == "ok"
            if ready:
                path = "/v1/me" if origin == API else "/v1/chat/completions"
                req = Request(origin + path, data=None if origin == API else b"{}")
                try:
                    with urlopen(req, timeout=8):
                        raise RuntimeError("Anonymous access was accepted")
                except HTTPError as err:
                    require(err.code == 401, "Unexpected authentication result")
                print("Verified", origin, revision, "health + authorization", flush=True)
                return
        except OSError:
            pass
        time.sleep(min(attempt + 1, 5))
    raise RuntimeError("Deployment revision or readiness check failed")


class Delivery:
    def __init__(self):
        self.bucket = os.environ["DEPLOY_BUCKET"]
        self.prefix = "actions/" + secrets.token_hex(16) + "/"
        self.keys = set()
        self.account = os.environ["DEPLOY_ROLE"].split(":")[3]
        auth = dict(access_key_id=os.environ["ALIBABA_CLOUD_ACCESS_KEY_ID"],
                    access_key_secret=os.environ["ALIBABA_CLOUD_ACCESS_KEY_SECRET"],
                    security_token=os.environ["ALIBABA_CLOUD_SECURITY_TOKEN"])
        provider = oss.credentials.StaticCredentialsProvider(*auth.values())

        def store(internal):
            cfg = oss.config.load_default()
            cfg.region = REGION
            cfg.credentials_provider = provider
            cfg.use_internal_endpoint = internal
            cfg.readwrite_timeout = 180
            return oss.Client(cfg)

        self.store = store(False)
        self.journal = Journal(self.store, self.bucket, FUNCTION)
        self.vpc = store(True)
        self.ecs = ECS(Config(**auth, region_id=REGION, endpoint=f"ecs.{REGION}.aliyuncs.com"))
        self.fc = FC(Config(**auth, region_id=REGION, endpoint=f"{self.account}.{REGION}.fc.aliyuncs.com", read_timeout=60000))

    def upload(self, name, body):
        key = self.prefix + name
        self.keys.add(key)
        if len(body) > 6 * 1024 * 1024:
            self.store.uploader().upload_from(oss.PutObjectRequest(bucket=self.bucket, key=key), io.BytesIO(body))
        else:
            self.store.put_object(oss.PutObjectRequest(bucket=self.bucket, key=key, body=body))
        return key

    def host(self, data, operation):
        key = self.upload(operation + ".tgz", data)
        ack = self.prefix + operation + "-" + secrets.token_hex(8) + ".result"
        self.keys.add(ack)
        source = self.vpc.presign(oss.GetObjectRequest(bucket=self.bucket, key=key), expires=timedelta(minutes=8)).url
        result = self.vpc.presign(oss.PutObjectRequest(bucket=self.bucket, key=ack), expires=timedelta(minutes=8)).url
        digest = hashlib.sha256(data).hexdigest()
        ticket = base64.b64encode(f"{source}\n{digest}\n{result}\n".encode()).decode()
        self.ecs.invoke_command(ecs.InvokeCommandRequest(
            region_id=REGION, command_id=os.environ["DEPLOY_COMMAND"], instance_id=[os.environ["DEPLOY_INSTANCE"]],
            client_token=secrets.token_hex(16), parameters={"ticket": ticket},
        ))
        print("Deployment host command submitted", operation, flush=True, file=sys.stderr)
        until = time.monotonic() + 330
        while time.monotonic() < until:
            receipt = read_object(self.store, self.bucket, ack)
            if receipt is None:
                time.sleep(4)
                continue
            if receipt in (b"failed-install", b"failed-download"):
                raise RuntimeError("Host " + receipt.decode())
            require(receipt == ("ok-" + digest).encode(), "Host receipt mismatch")
            return
        raise TimeoutError("Host did not confirm delivery")

    def fc_source(self, name, package):
        key = self.upload(name + ".zip", package)
        return fc.InputCodeLocation(oss_bucket_name=self.bucket, oss_object_name=key)

    def stage_gateway(self, commit, code):
        layers = runtime_layers(self.fc, self.account, self.fc_source)
        body = gateway_input(code, layers, self.fc_source, self.account)
        self.fc.update_function(FUNCTION, fc.UpdateFunctionRequest(body=body))
        version = publish_version(self.fc, "Xenix " + commit)
        print("FC published version", version, flush=True)
        return version

    def discard(self, key):
        self.store.delete_object(oss.DeleteObjectRequest(bucket=self.bucket, key=key))
        self.keys.discard(key)

    def close(self):
        for key in list(self.keys):
            self.discard(key)


def require_head(commit):
    ref = json.loads(output("gh", "api", f"repos/{REPO}/git/ref/heads/" + target["branch"]))
    require(ref["object"]["sha"] == commit, "A newer target branch revision supersedes this run")


def gateway_revision():
    with urlopen(AI + "/healthz", timeout=10) as res:
        revision = res.headers.get("X-Xenix-Revision", "")
        require(re.fullmatch("[0-9a-f]{16}", revision) and json.load(res)["status"] == "ok", "Unknown live build")
        return revision


def verify_pair(delivery, version, revision):
    require_route(delivery.fc)
    require(active_version(delivery.fc) == version, "Serving alias changed during verification")
    probe(AI, revision)
    probe(API, revision)


def restore(delivery, release):
    # A lost switch response is ambiguous. Never undo another operator's change.
    require_route(delivery.fc)
    serving = active_version(delivery.fc)
    if serving == release.candidate:
        switch(delivery.fc, release.previous)
    else:
        require(serving == release.previous, "Unexpected alias, leaving recovery pending")
    # Revoke any late download before queuing rollback behind the same ECS receive lock.
    delivery.discard(release.prefix + "deploy.tgz")
    if release.before != release.revision:
        delivery.host(host_package(release.commit, {}, "rollback"), "rollback")
    verify_pair(delivery, release.previous, release.before)
    delivery.journal.finish()
    print("Verified recovery", release.previous, release.before, flush=True)


def reconcile(delivery):
    pending = delivery.journal.pending()
    if not pending:
        return
    print("Checking interrupted release", pending.revision, pending.candidate, flush=True)
    if active_version(delivery.fc) == pending.candidate:
        try:
            verify_pair(delivery, pending.candidate, pending.revision)
        except Exception:
            restore(delivery, pending)
        else:
            delivery.journal.finish()
            return pending.commit
    else:
        restore(delivery, pending)


def activate(delivery, release, package):
    delivery.journal.begin(release)
    try:
        try:
            delivery.host(package, "deploy")
        except (TimeoutError, oss.exceptions.OperationError):
            # A missing ACK does not justify replaying migrations. Recheck under the host lock.
            print("Delivery receipt unavailable, verifying installation on the host", flush=True)
            delivery.discard(release.prefix + "deploy.tgz")
            delivery.host(host_package(release.commit, {}, "verify"), "verify")
        probe(API, release.revision)
        require_head(release.commit)
        require_route(delivery.fc)
        require(active_version(delivery.fc) == release.previous, "FC alias changed during release")
        switch(delivery.fc, release.candidate)
        verify_pair(delivery, release.candidate, release.revision)
    except Exception:
        restore(delivery, release)
        raise
    delivery.journal.finish()
    if path := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as summary:
            summary.write(f"### 消费版服务发布\n\n两端构建 `{release.revision}`，"
                          f"FC 版本 `{release.previous} → {release.candidate}`。"
                          "域名路由、别名、主机和网关健康检查、匿名访问拒绝均已核实。\n")


def publish():
    commit = os.environ["GITHUB_SHA"]
    require(re.fullmatch("[a-f0-9]{40}", commit), "Invalid Git revision")
    files = local_bundle(commit)
    require_head(commit)
    delivery = Delivery()
    try:
        require_route(delivery.fc)
        if reconcile(delivery) == commit:
            print("Interrupted publication already serves this revision", flush=True)
            return
        previous = active_version(delivery.fc)
        before = gateway_revision()
        print("FC serving version", previous, before, flush=True)
        require_head(commit)
        candidate = delivery.stage_gateway(commit, files["edge.mjs"])
        release = Release(commit, before, previous, candidate, delivery.prefix)
        require_head(commit)
        print("Applying forward-only migrations and host release", flush=True)
        activate(delivery, release, host_package(commit, files, "deploy"))
    finally:
        delivery.close()


def main():
    # Only report local call sites. Provider messages, error codes and subprocess output can contain secrets.
    import logging
    import traceback
    # SDK loggers may include request URLs or whole remote configuration objects.
    logging.disable(logging.CRITICAL)
    try:
        publish()
    except Exception as exc:
        frames = [f"{frame.name}:{frame.lineno}" for frame in traceback.extract_tb(exc.__traceback__)
                  if Path(frame.filename).name in {"deploy.py", "fc_release.py"}]
        cause = getattr(exc, "inner_exception", None)
        print("Deployment failed", type(exc).__name__, type(cause).__name__ if cause else "",
              " → ".join(frames), file=sys.stderr)
        raise SystemExit(1) from None
    finally:
        logging.disable(logging.NOTSET)


if __name__ == "__main__":
    main()
