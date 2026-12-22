from __future__ import annotations

import sys

from .operations import BY_WIRE_NAME


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2:
        print("Usage: python -m xenix.services.ml.remote_worker <entrypoint> <task-dir>", file=sys.stderr)
        return 2
    entrypoint_name, task_dir = args
    entrypoint = BY_WIRE_NAME.get(entrypoint_name)
    if entrypoint is None:
        print(f"Unsupported ML worker entrypoint: {entrypoint_name}", file=sys.stderr)
        return 2
    entrypoint(task_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
