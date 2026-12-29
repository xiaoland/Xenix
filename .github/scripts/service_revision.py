"""Compare each running service with its own build inputs, including shared contracts."""
import json
import os
from pathlib import Path
import sys
from urllib.error import URLError

from await_workflow import wait

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "infra/consumer/ops"))
from service_inputs import changed, revision

WORKFLOWS = {"api": "consumer-backend-cd.yml", "gateway": "consumer-gateway-cd.yml"}


def differs(service):
    from target import api, gateway, name

    try:
        current = revision({"api": api, "gateway": gateway}[service])
    except (URLError, OSError, RuntimeError):
        return True
    print(service, "serving", current, flush=True)
    return changed(service, current, name=name)


def main(mode):
    if mode == "wait":
        for service, workflow in WORKFLOWS.items():
            if differs(service):
                wait(workflow)
        return
    if mode == "release":
        for workflow in [*WORKFLOWS.values(), "consumer-analytics-cd.yml"]:
            wait(workflow)
        return
    if mode == "verify":
        if os.environ["REQUESTED"] != os.environ["GITHUB_SHA"]:
            raise SystemExit("Expected the requested candidate")
        for service in WORKFLOWS:
            if differs(service):
                raise SystemExit(f"{service} is not serving the candidate inputs")
        return
    if mode == "plan":
        component = sys.argv[2]
        publish = True
        if os.environ["GITHUB_REF_NAME"] == "main":
            from release_versions import changed as version_change

            event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
            publish = bool(version_change(event["before"], "HEAD", "backend/package.json"))
        build = publish and component != "analytics" and (
            os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch" or differs(component))
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print(f"build={str(build).lower()}", file=output)
            print(f"publish={str(publish).lower()}", file=output)
        return
    raise SystemExit("Unknown delivery operation")


if __name__ == "__main__":
    main(sys.argv[1])
