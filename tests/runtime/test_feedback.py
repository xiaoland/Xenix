"""Check the route verdict against a real miniature pytest run."""

import json
import os

import pytest

from scripts import feedback, prepare, run_pytest


@pytest.fixture(autouse=True)
def isolate_nested_pytest(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prepare, "prepare", lambda: None)
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)


@pytest.mark.parametrize(
    ("options", "body", "expected", "passed", "skipped", "deselected"),
    [
        ("", "pass", 0, 2, 0, 0),
        ("-k test_first", "pass", 1, 1, 0, 1),
        ("-p xdist.plugin -n 2 -k test_first", "assert False", 4, 0, 0, 0),
        ("--setup-only", "pass", 4, 0, 0, 0),
        ("--collect-only", "pass", 4, 0, 0, 0),
        ("", "pytest.skip('offline')", 1, 1, 1, 0),
        ("", "assert False", 1, 1, 0, 0),
    ],
    ids=["complete", "partial", "distributed-filter", "fixtures-only", "collection-only", "skipped", "failed"],
)
def test_route_requires_each_test_body_to_pass(
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    options: str,
    body: str,
    expected: int,
    passed: int,
    skipped: int,
    deselected: int,
) -> None:
    pytester.makepyfile(test_probe=f"import pytest\n\ndef test_first(): pass\n\ndef test_second(): {body}\n")
    monkeypatch.setitem(feedback.ROUTES, "probe", ("test_probe.py",))
    pytester.makeini(f"[pytest]\naddopts = {options}\n")
    monkeypatch.setenv("XENIX_UI_ARTIFACT_DIR", str(pytester.path))
    assert feedback.main(["probe", "--output", "runs"]) == expected
    (result,) = (pytester.path / "runs").glob("probe-*/result.json")
    summary = json.loads(result.read_bytes())
    assert summary["exit_code"] == expected
    assert (summary["passed"], summary["skipped"], summary["deselected"]) == (passed, skipped, deselected)
    if body == "assert False" and not options:
        assert summary["failures"] == [{"nodeid": "test_probe.py::test_second", "phase": "call"}]


@pytest.mark.parametrize("source", ["environment", "project"])
@pytest.mark.parametrize("option", ["--ignore=checks/test_bad.py", "--ignore-glob=**/test_bad.py"])
def test_route_cannot_lose_a_failing_file_before_collection(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, option: str, source: str,
) -> None:
    checks = pytester.mkdir("checks")
    (checks / "test_good.py").write_text("def test_good(): pass\n")
    (checks / "test_bad.py").write_text("def test_bad(): assert False\n")
    monkeypatch.setitem(feedback.ROUTES, "probe", ("checks",))
    if source == "project":
        pytester.makeini(f"[pytest]\naddopts = {option}\n")
    else:
        pytester.makeini("[pytest]")
        monkeypatch.setenv("PYTEST_ADDOPTS", option)
    monkeypatch.setenv("XENIX_UI_ARTIFACT_DIR", "outer")
    expected = 1 if source == "environment" else 4
    assert feedback.main(["probe", "--output", "runs"]) == expected
    (result,) = (pytester.path / "runs").glob("probe-*/result.json")
    summary = json.loads(result.read_bytes())
    assert summary["exit_code"] == expected
    if source == "environment":
        assert summary["tests"] == 2 and summary["passed"] == 1
        assert summary["failures"] == [{"nodeid": "checks/test_bad.py::test_bad", "phase": "call"}]
        assert os.environ["PYTEST_ADDOPTS"] == option
    assert os.environ["XENIX_UI_ARTIFACT_DIR"] == "outer"


def test_verification_owns_discovery_while_ordinary_tests_respect_local_patterns(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch,
) -> None:
    checks = pytester.mkdir("checks")
    (checks / "test_good.py").write_text("def test_good(): pass\n")
    nested = checks / "nested"
    nested.mkdir()
    (nested / "test_bad.py").write_text("class TestRegression:\n    def test_bad(self): assert False\n")
    pytester.makeini(
        "[pytest]\npython_files = test_good.py\npython_classes = Example\nnorecursedirs = nested\n"
        "addopts = -o python_functions=test_good\n"
    )
    monkeypatch.setitem(feedback.ROUTES, "probe", ("checks",))
    assert run_pytest.main(["checks", "-q"]) == 0
    assert feedback.main(["probe", "--output", "runs"]) == 1
    (result,) = (pytester.path / "runs").glob("probe-*/result.json")
    summary = json.loads(result.read_bytes())
    assert summary["tests"] == 2 and summary["passed"] == 1
    assert summary["failures"] == [{"nodeid": "checks/nested/test_bad.py::TestRegression::test_bad", "phase": "call"}]


@pytest.mark.parametrize(
    ("options", "status"),
    [
        ([], 0),
        (["--collect-only"], 4),
        (["--setup-only"], 4),
        (["--setup-plan"], 4),
        (["--ignore=tests/test_second.py"], 4),
        (["--lf"], 4),
        (["tests/test_probe.py"], 4),
        (["-k", "test_first"], 1),
    ],
)
def test_full_portfolio_requires_execution_and_all_files(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, options: list[str], status: int,
) -> None:
    pytester.makeini("[pytest]\ntestpaths = tests\n")
    tests = pytester.mkdir("tests")
    (tests / "test_probe.py").write_text("def test_first(): pass\n")
    (tests / "test_second.py").write_text("import pytest\ndef test_second(): pytest.skip('other platform')\n")
    monkeypatch.setattr(feedback, "ROUTES", {"probe": ("tests/test_probe.py",)})
    assert run_pytest.main(["--check-feedback-routes", "-q", *options]) == status


@pytest.mark.parametrize(
    ("selector", "status"),
    [
        ("tests", 1),
        ("tests/test_flow.py", 1),
        ("tests/test_flow.py::test_case[works]", 0),
        ("tests/test_flow.py::test_case[skipped]", 1),
        ("tests/test_flow.py::test_case[missing]", 4),
    ],
)
def test_full_portfolio_requires_the_exact_routed_cases_to_pass(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, selector: str, status: int,
) -> None:
    pytester.makeini("[pytest]\ntestpaths = tests\n")
    (pytester.mkdir("tests") / "test_flow.py").write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('case', ['works', 'skipped'])\n"
        "def test_case(case):\n"
        "    if case == 'skipped': pytest.skip('unavailable')\n"
    )
    monkeypatch.setattr(feedback, "ROUTES", {"probe": (selector,)})
    assert run_pytest.main(["--check-feedback-routes", "-q"]) == status
