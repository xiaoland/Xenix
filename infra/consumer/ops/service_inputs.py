"""Decide releases and validate desktop candidates against each service's own live revision."""
import json
from pathlib import Path
import re
import subprocess
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[3]
BUILD = json.loads((ROOT / "backend/services.json").read_text())
COMMON = ("backend/contract/", "backend/.node-version", "backend/pnpm-lock.yaml", "backend/tsconfig.json",
          "backend/scripts/bundle.mjs", "backend/scripts/build-options.mjs", "backend/services.json")
HOST = ("backend/drizzle/", "infra/consumer/ops/target.py", "infra/consumer/host/", "infra/consumer/jinshuju/poll",
        "infra/consumer/jinshuju/browser.mjs", "infra/consumer/jinshuju/reader-policy.mjs",
        "infra/consumer/jinshuju/xenix-jsj-viewer.service")
TARGET_KEYS = {
    "api": ("api", "zone", "readerDir", "network", "mail", "rolePrefix", "delivery", "region", "name"),
    "gateway": ("gateway", "zone", "region", "function", "fc"),
}


def affects(service, path):
    if path.startswith("backend/src/"):
        source = path.removeprefix("backend/src/")
        if source in BUILD["shared"]:
            return True
        return (source in BUILD["gatewayOnly"]) == (service == "gateway")
    inputs = HOST if service == "api" else ("infra/consumer/gateway-runtime.json",)
    return any(path.startswith(i) if i.endswith("/") else path == i for i in COMMON + inputs)


def changed(service, base, head="HEAD", *, name):
    """The base is the deployed source, never just the previous push."""
    def git(*args):
        return subprocess.check_output(["git", *args])
    paths = git("diff", "--no-renames", "--name-only", base, head, "--").decode().splitlines()
    if any(affects(service, p) for p in paths):
        return True
    manifest = "backend/package.json"
    if manifest in paths:
        def package(ref):
            data = json.loads(git("show", f"{ref}:{manifest}"))
            # Check and dev commands do not participate in building or running a release.
            scripts = data.pop("scripts", {})
            return data, scripts.get("build"), scripts.get("start")
        if package(base) != package(head):
            return True
    inventory = f"infra/consumer/targets/{name}.json"
    if inventory not in paths:
        return False
    before, after = (json.loads(git("show", f"{ref}:{inventory}")) for ref in (base, head))
    return any(before.get(key) != after.get(key) for key in TARGET_KEYS[service])


def revision(origin):
    with urlopen(origin + "/healthz", timeout=15) as response:
        value = response.headers.get("X-Xenix-Revision", "")
        if not re.fullmatch("[a-f0-9]{16}", value) or json.load(response)["status"] != "ok":
            raise RuntimeError("Missing healthy service revision")
        return value
