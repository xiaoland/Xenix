"""Compare each running service with its own build inputs, including shared contracts."""
import os
from pathlib import Path
import sys
from urllib.error import URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "infra/consumer/ops"))
from service_inputs import changed, revision


def differs(service):
    from target import api, gateway, name

    try:
        current = revision({"api": api, "gateway": gateway}[service])
    except (URLError, OSError, RuntimeError):
        return True
    print(service, "serving", current, flush=True)
    return changed(service, current, name=name)


if __name__ == "__main__":
    build = sys.argv[1] != "analytics" and differs(sys.argv[1])
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print(f"build={str(build).lower()}", file=output)
