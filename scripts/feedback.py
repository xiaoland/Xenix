"""Run a named offline product check in a fresh evidence directory."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from xml.etree import ElementTree

ROUTES = {
    "turn": ("tests/ui_models",),
    "conversation": (
        "tests/ui/test_connected_conversation_acceptance.py"
        "::test_desktop_composer_model_switch_persists_and_survives_window_restart[recover-after-401]",
    ),
    "jobs": (
        "tests/runtime/test_job_scheduler.py",
        "tests/knowledge/test_knowledge_job_handlers.py",
        "tests/runtime/test_job_service.py",
    ),
    "cleaning": (
        "tests/ml/test_data_cleaning_service.py",
        "tests/ml/test_ml_foundation_profile_cleaning.py",
    ),
    "lab": ("tests/ui/test_ui_lab.py",),
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("route", choices=ROUTES, nargs="?")
    parser.add_argument("--list", action="store_true", help="Print exact pytest selectors as JSON")
    parser.add_argument("--output", type=Path, default=Path(".runtime/feedback"), help="Parent directory for new runs")
    args = parser.parse_args(argv)
    if args.list:
        print(json.dumps(ROUTES, indent=2))
        return 0
    if not args.route:
        parser.error("choose a route or use --list")

    import pytest

    from scripts.run_pytest import CheckedRun, main as run_pytest

    args.output.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix=f"{args.route}-", dir=args.output))
    print(f"Evidence: {run}", flush=True)
    report = run / "pytest.xml"
    selectors = ROUTES[args.route]
    started = time.monotonic()
    execution = CheckedRun({args.route: selectors})
    cases: list[ElementTree.Element] = []
    try:
        with pytest.MonkeyPatch.context() as environment:
            # --ignore can hide whole files before pytest reports deselection.
            if os.environ.get("PYTEST_ADDOPTS"):
                print("Ignoring PYTEST_ADDOPTS for this named route.", file=sys.stderr)
                environment.delenv("PYTEST_ADDOPTS")
            environment.setenv("XENIX_UI_ARTIFACT_DIR", str(run / "ui"))
            code = run_pytest(
                ["--prepare", *selectors, "-q", "--tb=short", f"--junitxml={report}"], checked=execution,
            )
        if report.is_file():
            cases = ElementTree.parse(report).findall(".//testcase")
    except (OSError, subprocess.CalledProcessError, SystemExit, ElementTree.ParseError) as exc:
        print(f"Feedback failed: {exc}", file=sys.stderr)
        code = 1
    skipped = sum(case.find("skipped") is not None for case in cases)
    if not code and (execution.skipped or skipped or execution.passed != len(cases)):
        print("Incomplete feedback: this route requires every selected test to run.", file=sys.stderr)
        code = 1
    result = {
        "route": args.route,
        "selectors": selectors,
        "tests": len(cases),
        "passed": execution.passed,
        "failures": execution.failures,
        "skipped": skipped,
        "deselected": execution.deselected,
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "exit_code": code,
    }
    (run / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"Result: {run / 'result.json'}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
