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
from urllib.parse import urlparse
from urllib.request import Request, urlopen
import zipfile

import alibabacloud_oss_v2 as oss
from alibabacloud_ecs20140526 import models as ecs
from alibabacloud_ecs20140526.client import Client as ECS
from alibabacloud_fc20230330 import models as fc
from alibabacloud_fc20230330.client import Client as FC
from alibabacloud_tea_openapi.models import Config

ROOT = Path(__file__).resolve().parents[3]
REPO = "xiaoland/Xenix"
FILES = {name + ".mjs" for name in ("server", "migrate", "review", "edge", "gateway-pricing", "jinshuju-reader")}


def output(*args):
    return subprocess.check_output(args, cwd=ROOT, stderr=subprocess.DEVNULL)


FUNCTION = target["function"]
HOST = ROOT / "infra/consumer/host"
RUNTIME = {
    "node": "e6ec2c188d83d813f81f2de8aea084d74dce603ac1abedd0a30ad941b10087b2",
    "agentgateway": "69ed119d794b772eaeab84e7384043a8557c3b336c7a1988284ad682549bb191",
}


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


def gateway_package(previous, code):
    # Preserve only the two pinned executables. No live config, credentials or old JS enter the candidate.
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(previous)) as old, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=2) as new:
        for name, digest in RUNTIME.items():
            data = old.read(name)
            require(hashlib.sha256(data).hexdigest() == digest, "Unexpected FC runtime")
            new.writestr(old.getinfo(name), data)
        new.writestr("edge.mjs", code)
    return out.getvalue()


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
        account = os.environ["DEPLOY_ROLE"].split(":")[3]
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
        self.vpc = store(True)
        self.ecs = ECS(Config(**auth, region_id=REGION, endpoint=f"ecs.{REGION}.aliyuncs.com"))
        self.fc = FC(Config(**auth, region_id=REGION, endpoint=f"{account}.{REGION}.fc.aliyuncs.com", read_timeout=60000))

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
        ack = self.prefix + operation + ".result"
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
            try:
                response = self.store.get_object(oss.GetObjectRequest(bucket=self.bucket, key=ack))
            except oss.exceptions.OperationError as exc:
                # OSS wraps the service's NoSuchKey while the instance is still deploying.
                service = exc.unwrap()
                if not isinstance(service, oss.exceptions.ServiceError) or service.status_code != 404:
                    raise
                time.sleep(4)
                continue
            receipt = response.body.read()
            if receipt in (b"failed-install", b"failed-download"):
                raise RuntimeError("Host " + receipt.decode())
            require(receipt == ("ok-" + digest).encode(), "Host receipt mismatch")
            return
        raise RuntimeError("Host did not confirm delivery")

    def previous(self):
        url = self.fc.get_function_code(FUNCTION, fc.GetFunctionCodeRequest()).body.url
        ref = urlparse(url)
        require(ref.scheme == "https" and ref.hostname.endswith(f".oss-{REGION}.aliyuncs.com"), "Unexpected code origin")
        with urlopen(url, timeout=120) as res:
            return res.read(150_000_000)

    def gateway(self, key):
        code = fc.InputCodeLocation(oss_bucket_name=self.bucket, oss_object_name=key)
        self.fc.update_function(FUNCTION, fc.UpdateFunctionRequest(body=fc.UpdateFunctionInput(code=code)))

    def close(self):
        for key in self.keys:
            self.store.delete_object(oss.DeleteObjectRequest(bucket=self.bucket, key=key))


def publish():
    commit = os.environ["GITHUB_SHA"]
    require(re.fullmatch("[a-f0-9]{40}", commit), "Invalid Git revision")
    files = local_bundle(commit)
    print("Deploying from the current build of", commit, flush=True)
    delivery = Delivery()
    host_changed = gateway_changed = False
    try:
        previous = delivery.previous()
        candidate = gateway_package(previous, files["edge.mjs"])
        # Stage the largest upload before changing either live service.
        print("Uploading verified FC package", flush=True)
        candidate_key = delivery.upload("candidate.zip", candidate)
        require(json.loads(output("gh", "api", f"repos/{REPO}/git/ref/heads/" + target["branch"]))["object"]["sha"] == commit,
                "A newer target branch revision supersedes this run")
        print("Applying forward-only migrations and host release", flush=True)
        delivery.host(host_package(commit, files, "deploy"), "deploy")
        host_changed = True
        probe(API, commit[:16])
        print("Updating existing FC code only", flush=True)
        delivery.gateway(candidate_key)
        gateway_changed = True
        probe(AI, commit[:16])
        probe(API, commit[:16])
    except Exception:
        try:
            if gateway_changed:
                print("Restoring previous FC package", flush=True)
                delivery.gateway(delivery.upload("restore.zip", previous))
        finally:
            if host_changed:
                print("Restoring previous host release without reversing schema", flush=True)
                delivery.host(host_package(commit, files, "rollback"), "rollback")
        raise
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
                  if Path(frame.filename).name == "deploy.py"]
        print("Deployment failed", type(exc).__name__, " → ".join(frames), file=sys.stderr)
        raise SystemExit(1) from None
    finally:
        logging.disable(logging.NOTSET)


if __name__ == "__main__":
    main()
