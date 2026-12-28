"""Keep private deployment state separate from replaceable tools and build output."""
from target import name
import os
from pathlib import Path


def location(name: str, default: Path) -> Path:
    value = Path(os.environ.get(name) or default).expanduser()
    if not value.is_absolute():
        raise ValueError(f"{name} must be absolute")
    return value.resolve()


state = location("XENIX_DEPLOY_STATE", Path.home() / ".local/state/xenix/terraform" / name)


def tools_dir() -> Path:
    # A checkout on an external Mac volume shares tools with worktrees on that volume.
    volume = next((p for p in Path(__file__).resolve().parents if p.parent == Path("/Volumes")), None)
    if not os.getenv("XENIX_DEPLOY_TOOLS") and not volume:
        raise SystemExit("Set XENIX_DEPLOY_TOOLS to a directory on the development volume")
    tools = location("XENIX_DEPLOY_TOOLS", (volume or Path("/")) / ".dev-cache/xenix" / name)
    if tools.is_relative_to(state) or state.is_relative_to(tools):
        raise SystemExit("Deployment tools and private state must use separate directories")
    return tools


if __name__ == "__main__":
    import sys

    print({"state": state, "tools": tools_dir()}[sys.argv[1]])
