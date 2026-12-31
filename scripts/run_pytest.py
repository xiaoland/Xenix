from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest


class CheckedRun:
    """Observe actual outcomes for named routes and the full offline portfolio."""

    def __init__(self, routes: Mapping[str, Sequence[str]], *, full: bool = False) -> None:
        self.routes = {selector: name for name, selectors in routes.items() for selector in selectors}
        self.selectors = ["tests"] if full else list(self.routes)
        self.pending: set[str] = set()
        self.collected = 0
        self.deselected = 0
        self.passed = 0
        self.skipped = 0
        self.failures: list[dict[str, str]] = []

    def pytest_configure(self, config: pytest.Config) -> None:
        # These filters can drop files before pytest reports any deselection.
        filters = ("ignore", "ignore_glob", "lf")
        if config.args != self.selectors or any(config.getoption(key, default=False) for key in filters):
            raise pytest.UsageError("Verification requires the complete selection. Use 'pdm run test' for filters.")
        # Workers don't forward pytest_deselected to the controller.
        if config.getoption("numprocesses", default=0) or config.getoption("dist", default="no") != "no":
            raise pytest.UsageError("Verification requires local collection. Remove xdist options.")
        dry_runs = ("collectonly", "setuponly", "setupplan")
        if any(config.getoption(key, default=False) for key in dry_runs):
            raise pytest.UsageError("Verification requires test execution. Use 'pdm run test' for dry runs.")

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        self.collected = len(session.items)
        matched: set[str] = set()
        for item in session.items:
            matches = {node.nodeid for node in item.listchain() if node.nodeid in self.routes}
            if matches:
                matched.update(matches)
                self.pending.add(item.nodeid)
        missing = [f"{name}: {path}" for path, name in self.routes.items() if path not in matched]
        if missing:
            raise pytest.UsageError("Feedback selectors matched no tests:\n" + "\n".join(missing))

    def pytest_deselected(self, items: Sequence[pytest.Item]) -> None:
        self.deselected += len(items)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.failed:
            self.failures.append({"nodeid": report.nodeid, "phase": report.when})
        elif report.when == "call" and report.passed:
            self.passed += 1
            self.pending.discard(report.nodeid)
        elif report.when in ("setup", "call") and report.skipped:
            self.skipped += 1

    @property
    def complete(self) -> bool:
        # A dry run can write one JUnit record per item without running a single body.
        return (
            self.passed > 0 and self.passed + self.skipped == self.collected
            and not self.deselected and not self.failures and not self.pending
        )


def _testmon_environment(root: Path) -> str:
    """Testmon traces Python execution. Keep other test inputs in the baseline identity."""
    digest = hashlib.sha256()
    for pattern in (
        "pyproject.toml", "pdm.lock", "release.toml", "xenix.spec", "native/knowledge_ocr/runtime.lock.json",
        "src/xenix/translations/*.ts", "src/xenix/resources/**/*", "src/xenix/services/agent/skills/*/**/*",
        "tests/**/fixtures/**/*",
    ):
        for path in sorted(root.glob(pattern)):
            if path.suffix in {".py", ".pyc"} or not path.is_file():
                continue
            digest.update(path.relative_to(root).as_posix().encode("utf-8") + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _has_basetemp_argument(args: list[str]) -> bool:
    return any(arg == "--basetemp" or arg.startswith("--basetemp=") for arg in args)


def _default_basetemp() -> Path:
    root = Path(tempfile.gettempdir()) / "xenix-native-pytest-runs"
    root.mkdir(parents=True, exist_ok=True)
    prefix = f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-"
    # Benchmark tooling can call pytest.main more than once in the same process.
    # Reserve a fresh directory so a later run cannot clear an earlier run's evidence.
    return Path(tempfile.mkdtemp(prefix=prefix, dir=root))


def main(argv: list[str] | None = None, *, checked: CheckedRun | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not __package__ and ("--prepare" in args or "--check-feedback-routes" in args):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    if "--prepare" in args:
        from scripts.prepare import prepare

        args.remove("--prepare")
        prepare()
    if "--direct" in args:
        args.remove("--direct")
    if "--testmon" in args:
        baseline = _testmon_environment(Path(__file__).resolve().parents[1])
        args.append(f"--testmon-env={baseline}")
    if not _has_basetemp_argument(args):
        basetemp = _default_basetemp()
        args.append(f"--basetemp={basetemp}")
    if "--check-feedback-routes" in args:
        from scripts.feedback import ROUTES

        args.remove("--check-feedback-routes")
        checked = CheckedRun(ROUTES, full=True)
    if checked is None:
        return pytest.main(args)

    # Discovery happens before collection hooks can count missing files or functions.
    # Apply the repository's test naming conventions after project and CLI overrides.
    args.extend((
        "--override-ini=python_files=test_*.py *_test.py",
        "--override-ini=python_classes=Test",
        "--override-ini=python_functions=test",
        "--override-ini=norecursedirs=.*",
    ))
    code = pytest.main(args, plugins=[checked])
    if not code and not checked.complete:
        sys.stdout.flush()
        if checked.pending:
            print("Feedback tests did not pass:\n" + "\n".join(sorted(checked.pending)), file=sys.stderr)
        else:
            print("Incomplete verification. Every selected test needs an outcome.", file=sys.stderr)
        return 1
    return code


if __name__ == "__main__":
    raise SystemExit(main())
