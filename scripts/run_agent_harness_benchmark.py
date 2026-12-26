"""CLI entry point for explicit real-provider Agent Harness benchmarks."""

from __future__ import annotations

import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.run_pytest import main as run_pytest
from tests.e2e.agent_harness._infra.dispatch import benchmark_pytest_arguments


def main(argv: list[str] | None = None) -> int:
    """Delegate all collection, selection, and lifecycle control to pytest."""

    arguments = list(sys.argv[1:] if argv is None else argv)
    return run_pytest(benchmark_pytest_arguments(arguments))


if __name__ == "__main__":
    raise SystemExit(main())
