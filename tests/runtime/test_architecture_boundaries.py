"""Repository boundary diagnostics and a headless composition acceptance test."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from importlib import import_module
from pathlib import Path

import pytest

from scripts.check_boundaries import document_errors, source_errors
from tests.support.paths import PROJECT_ROOT

_SRC_ROOT = PROJECT_ROOT / "src" / "xenix"


@pytest.mark.parametrize(
    ("module", "option"),
    [("scripts.package_app", b"--dist-dir"), ("scripts.create_diagnostic_bundle", b"--output")],
)
def test_desktop_tools_start_without_pytest_source_paths(module: str, option: bytes) -> None:
    result = subprocess.run(
        [sys.executable, "-E", "-s", "-m", module, "--help"],
        cwd=PROJECT_ROOT, capture_output=True, timeout=45, check=True,
    )
    assert option in result.stdout


@pytest.mark.parametrize("name", ["agent", "llm", "ml"])
def test_public_service_types_match_lazy_exports(name: str) -> None:
    package = import_module(f"xenix.services.{name}")
    source = (_SRC_ROOT / "services" / name / "__init__.py").read_text(encoding="utf-8")
    declarations = {
        symbol.asname: ("." * node.level + (node.module or ""), symbol.name)
        for guard in ast.parse(source).body
        if isinstance(guard, ast.If) and isinstance(guard.test, ast.Name) and guard.test.id == "TYPE_CHECKING"
        for node in guard.body if isinstance(node, ast.ImportFrom)
        for symbol in node.names if symbol.asname is not None
    }
    assert set(declarations) == set(package.__all__)
    for exported, (module, symbol) in declarations.items():
        owner = import_module(module, package.__name__)
        assert getattr(package, exported) is getattr(owner, symbol), exported


@pytest.mark.parametrize(
    ("file", "statement", "forbidden"),
    [
        ("src/xenix/services/job.py", "from xenix import ui as widgets", "xenix.ui"),
        ("src/xenix/services/agent/__init__.py", "from ...ui import MainWindow", "xenix.ui"),
        ("src/xenix/services/job.py", "import sys, PySide6.QtCore as qt", "PySide6"),
        ("src/xenix/services/job.py", "import qtawesome as icons", "qtawesome"),
        ("src/xenix/services/llm/tool.py", "from .. import agent as tools", "xenix.services.agent"),
        ("src/xenix/ui/view.py", "from xenix.services import storage", "xenix.services.storage"),
        ("src/xenix/ui/widgets/view.py", "from ...services.storage import db", "xenix.services.storage"),
        ("src/xenix/ui/view.py", "import sqlite3 as db", "sqlite3"),
        ("tests/agent/test_public.py", "from xenix.services.agent import _data_tools", "_data_tools"),
        ("tests/e2e/test_delivery.py", "import xenix.services.agent._model_tools as tools", "_model_tools"),
        ("tests/ui/test_answer.py", "from .test_dialog import _build as make", "tests.ui.test_dialog._build"),
    ],
)
def test_forbidden_imports_report_location_and_target(file: str, statement: str, forbidden: str) -> None:
    path = Path(file)
    (error,) = source_errors(path, f"if True:\n    {statement}")
    assert error.startswith(f"{path}:2:") and forbidden in error


def test_boundary_checks_respect_module_names_and_owners() -> None:
    path = Path("src/xenix/services/llm/client.py")
    assert not list(source_errors(path, "from ..agent_contracts import Request\nimport xenix.ui_types"))
    assert not list(source_errors(Path("src/xenix/ui/view.py"), "from PySide6 import QtCore"))
    assert not list(source_errors(Path("tests/ui/test_answer.py"), "from .settings_fixture import build_dialog"))
    assert not list(source_errors(path, "# comment\n" * 1000))
    assert "1001 lines" in next(source_errors(path, "# comment\n" * 1001))


def test_type_suppressions_in_tests_are_not_string_literals() -> None:
    path = Path("tests/ui/test_dialog.py")
    directive = "# type: ignore[arg-type]"
    source = f"example = {directive!r}\ncall(bad)  {directive}\n"
    (error,) = source_errors(path, source)
    assert error.startswith(f"{path}:2:") and "[arg-type]" in error


def test_test_references_resolve_commands_and_relative_links(tmp_path: Path) -> None:
    folder = tmp_path / "tests" / "runtime"
    folder.mkdir(parents=True)
    (folder / "test_job.py").touch()
    path = Path("docs/40-deployment/runbook.md")
    (tmp_path / path.parent).mkdir(parents=True)
    source = """pdm run test tests/runtime/test_job.py::test_cancel
[Job](../../tests/runtime/test_job.py)
tests/runtime/test_*.py and backend/tests/node.py
artifacts/knowledge/tasks/imports/
pdm run test tests/test_old.py
[Lost](../../tests/runtime/missing.py)
tasks/old-run/
"""
    assert list(document_errors(tmp_path, path, source)) == [
        f"{path}:5: missing test tests/test_old.py",
        f"{path}:6: missing test ../../tests/runtime/missing.py",
        f"{path}:7: deployment runbook references volatile tasks/",
    ]


def test_shared_runtime_can_use_storage_without_qt(tmp_path: Path) -> None:
    script = """
import importlib.abc
import sys

sys.path.insert(0, sys.argv[1])

class RejectDesktopImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if (fullname.split(".")[0] in {"PySide6", "qtawesome"}
                or fullname == "xenix.ui" or fullname.startswith("xenix.ui.")):
            raise AssertionError(f"Desktop import in headless composition: {fullname}")

sys.meta_path.insert(0, RejectDesktopImports())

from xenix.services import agent, llm, ml
for package in (agent, llm, ml):
    assert not vars(package).keys() & set(package.__all__), package.__name__

from xenix.application_lifetime import ApplicationLifetime
from xenix.config import ensure_app_dirs
from xenix.observability import NullLLMUsageObservability
from xenix.runtime_composition import build_runtime_services
from xenix.services.dataset_contracts import RegisterDatasetInput
from xenix.services.storage import StorageBootstrapService

paths = ensure_app_dirs()
lifetime = ApplicationLifetime()
try:
    storage = StorageBootstrapService().initialize(paths)
    lifetime.add_cleanup("storage", storage.engine.dispose)
    runtime = build_runtime_services(
        paths=paths,
        context=storage,
        lifetime=lifetime,
        usage_observability=NullLLMUsageObservability(),
    )
    workspace = runtime.workspace
    runtime.start()
    workspace.conversations.create_thread(title="Headless analysis")
    assert [row.title for row in workspace.conversations.list_threads()] == ["Headless analysis"]
    assert workspace.jobs.list_jobs() == []

    upload = paths.temp / "sales.csv"
    upload.write_text("day,total\\n1,12\\n2,18\\n", encoding="utf-8")
    registered = workspace.datasets.register_dataset_attachment(RegisterDatasetInput(source_path=str(upload)))
    upload.unlink()
    attachment = workspace.datasets.dataset_attachment(registered.dataset_id)
    assert attachment.name == registered.name
    assert (attachment.row_count, attachment.column_count) == (2, 2)
    assert workspace.datasets.preview_dataset(attachment.dataset_id)["total"].to_list() == [12, 18]
finally:
    lifetime.close()
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", script, str(_SRC_ROOT.parent)],
        cwd=PROJECT_ROOT,
        env={**os.environ, "XENIX_APP_HOME": str(tmp_path / "headless-home")},
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=45,
        check=False,
    )
    assert result.returncode == 0, result.stderr
