"""Verify every failure phase with one isolated pytest-qt session."""

from __future__ import annotations

import json
from pathlib import Path

import pytest


def test_failure_evidence_survives_each_phase_and_stays_with_its_test(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = Path(__file__).resolve().parents[2]
    output = pytester.path / "artifacts"
    monkeypatch.setenv("XENIX_UI_ARTIFACT_DIR", str(output))
    pytester.makeini("[pytest]\nqt_api = pyside6")
    pytester.makeconftest(
        f"""
import os
import sys
sys.path.insert(0, {str(repo)!r})
sys.path.insert(0, {str(repo / "src")!r})
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest_plugins = ["tests.ui.pytest_plugin"]
from tests.ui.conftest import ui_render_environment
"""
    )
    # Both cases have the same truncated, filename-safe prefix.
    cases = ("x" * 180 + "+a", "x" * 180 + " a")
    pytester.makepyfile(
        f"""
import pytest
from PySide6.QtCore import qCritical
from PySide6.QtWidgets import QLabel

@pytest.fixture
def probe(qtbot, ui_artifacts, request):
    root = QLabel(request.node.name)
    root.resize(240, 60)
    qtbot.addWidget(root)
    ui_artifacts.register(root, name="probe")
    if request.node.name == "test_setup":
        raise RuntimeError("intentional setup failure")
    yield
    if request.node.name == "test_teardown":
        raise RuntimeError("intentional teardown failure")

def test_setup(probe):
    pass

@pytest.mark.parametrize("case", {cases!r})
def test_assertion(probe, case):
    assert False, case

@pytest.mark.qt_log_level_fail("CRITICAL")
def test_log(probe):
    qCritical("synthetic critical message")

def test_teardown(probe):
    pass

def test_success(probe):
    pass
"""
    )

    result = pytester.runpytest_subprocess("-q")
    result.assert_outcomes(failed=3, errors=2, passed=2)
    expected = {
        "test_setup": ("pytest-setup-failure", "setup"),
        **{f"test_assertion[{case}]": ("pytest-call-failure", "call") for case in cases},
        "test_log": ("pytest-call-failure", "call"),
        "test_teardown": ("pytest-teardown-failure", "pre-teardown"),
    }
    for index_path in output.glob("*/index.json"):
        index = json.loads(index_path.read_bytes())
        test = index["test_id"].split("::")[-1]
        reason, phase = expected.pop(test)
        assert index["roots"] == ["probe"]
        folder = index_path.parent / "probe"
        manifest = json.loads((folder / "manifest.json").read_bytes())
        for record in (index, manifest):
            assert record["reason"] == reason
            assert record["capture_phase"] == phase
        assert (folder / "actual.png").stat().st_size > 0
        assert (folder / "tree.json").stat().st_size > 0
        if test == "test_log":
            assert "synthetic critical message" in (folder / "qt.log").read_text(encoding="utf-8")
    assert not expected, f"Missing evidence for {sorted(expected)}"
