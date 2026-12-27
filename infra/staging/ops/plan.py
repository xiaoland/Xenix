"""Read-only comparison of the two existing staging Terraform roots."""

import json
import os
import shlex
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE = Path.home() / ".local/state/xenix/terraform/staging"


def identity(component):
    if component == "cloud":
        profile = json.loads(subprocess.check_output(["aliyun", "configure", "get"]))
        return {
            "ALICLOUD_ACCESS_KEY": profile["access_key_id"],
            "ALICLOUD_SECRET_KEY": profile["access_key_secret"],
            "ALICLOUD_SECURITY_TOKEN": profile["sts_token"],
            "ALICLOUD_REGION": "cn-shenzhen",
        }
    names = {"TENCENTCLOUD_SECRET_ID", "TENCENTCLOUD_SECRET_KEY", "TENCENTCLOUD_REGION"}
    home = Path.home() / "Development/homelab"
    source = subprocess.check_output(["products/edge/scripts/export-public-dns-terraform-env.sh"], cwd=home, text=True)
    values = {}
    for line in source.splitlines():
        if line.startswith("export TENCENTCLOUD_"):
            name, _, value = shlex.split(line)[1].partition("=")
            if name in names:
                values[name] = value
    if set(values) != names:
        raise SystemExit("Missing staging DNS credentials")
    return values


def compare(component):
    state = STATE / component
    if not (state / "terraform.tfstate").is_file():
        raise SystemExit(f"Restore existing state first: {component}")
    env = os.environ.copy()
    env.update(identity(component))
    directory = ROOT / component
    subprocess.run(
        ["terraform", "init", "-input=false", "-lockfile=readonly", f"-backend-config={state / 'backend.hcl'}"],
        env=env,
        cwd=directory,
        check=True,
    )
    result = subprocess.run(
        ["terraform", "plan", "-input=false", "-detailed-exitcode", f"-var-file={state / 'inputs.tfvars.json'}"],
        env=env,
        cwd=directory,
    )
    if result.returncode not in (0, 2):
        raise SystemExit(f"Plan failed: {component}")
    return result.returncode


if __name__ == "__main__":
    os.umask(0o077)
    raise SystemExit(max(compare("cloud"), compare("dns")))
