from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Never

import pytest

from PySide6.QtCore import QAbstractAnimation, QEvent, QTimer, QVariantAnimation
from PySide6.QtWidgets import QApplication, QHBoxLayout, QPushButton, QWidget
from pytestqt.qtbot import QtBot

from scripts.ui_lab import capture_all, capture_cli
from scripts.ui_lab.contracts import ScenarioHandle, ScenarioSpec
from scripts.ui_lab.verification import verify_captured_artifacts
from scripts.ui_lab.driver import configure_scenario_application, settle_scenario
from scripts.ui_lab.registry import get_scenario, list_scenarios
from tests.ui.pytest_plugin import UiArtifactRegistry
from tests.ui.scenario_adapter import attach_scenario
from xenix.ui.chatbot import ThreadDetailView
from xenix.ui.diagnostics import CapturePolicy, capture_ui_artifacts
from xenix.ui.semantic_identity import item_reference


SCENARIO_IDS = tuple(scenario.id for scenario in list_scenarios())
pytestmark = pytest.mark.ui_capture


def _build_scenario(qapp: QApplication, qtbot: QtBot, scenario_id: str) -> tuple[ScenarioSpec, ScenarioHandle]:
    scenario, handle = attach_scenario(qapp, qtbot, scenario_id)
    handle.root.resize(scenario.viewport_width, scenario.viewport_height)
    handle.root.show()
    qtbot.waitUntil(lambda: handle.root.isVisible() and handle.readiness())
    return scenario, handle


def _widgets_with_role(root: QWidget, role: str) -> list[QWidget]:
    return [
        widget
        for widget in root.findChildren(QWidget)
        if widget.accessibleIdentifier() == role
    ]


def test_cli_lists_registered_scenarios() -> None:
    # Discovery must stay independent of Qt and every production service.
    command = """
import runpy, sys
sys.modules["PySide6"] = None
sys.modules["xenix.services"] = None
runpy.run_module("scripts.ui_lab", run_name="__main__")
"""
    result = subprocess.run(
        [sys.executable, "-c", command, "--list", "--json"],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": "src", "PYTHONIOENCODING": "cp1252"},
    )
    payload = json.loads(result.stdout)

    assert tuple(item["id"] for item in payload) == SCENARIO_IDS
    assert [item["title"] for item in payload] == [scenario.title for scenario in list_scenarios()]


def test_missing_scenario_font_fails_instead_of_silently_capturing_icon_glyphs(qapp: QApplication) -> None:
    scenario = get_scenario("chat.empty")
    try:
        with pytest.raises(RuntimeError, match="capture requires the declared text font"):
            configure_scenario_application(qapp, replace(scenario, font_family="Xenix Missing Test Font"))
    finally:
        configure_scenario_application(qapp, scenario)


@pytest.mark.parametrize("scenario_id", SCENARIO_IDS)
def test_all_scenarios_build_without_runtime_services_or_state(
    qapp: QApplication,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    scenario_id: str,
) -> None:
    runtime_home = tmp_path / "must-not-be-created"
    monkeypatch.setenv("XENIX_APP_HOME", str(runtime_home))

    _scenario, handle = _build_scenario(qapp, qtbot, scenario_id)
    assert isinstance(handle.root, QWidget)
    handle.cleanup()
    assert not runtime_home.exists()


def test_feature_scenarios_use_production_semantic_contracts(
    qapp: QApplication, qtbot: QtBot, ui_artifacts: UiArtifactRegistry,
) -> None:
    _scenario, history = _build_scenario(qapp, qtbot, "main.history-populated")
    ui_artifacts.register(history.root, name="history-panel")
    assert {item_reference(widget) for widget in _widgets_with_role(
        history.root, "main.history.thread-item"
    )} == {"1", "2", "3"}
    history.cleanup()

    _scenario, settings = _build_scenario(qapp, qtbot, "settings.provider-and-ocr")
    ui_artifacts.register(settings.root, name="provider-and-ocr")
    assert len(_widgets_with_role(settings.root, "settings.llm.provider.selector")) == 1
    assert len(_widgets_with_role(settings.root, "settings.knowledge.ocr.setup")) == 1
    settings.cleanup()


def test_mixed_timeline_repeated_controls_have_authoritative_item_references(
    qapp: QApplication,
    qtbot: QtBot,
    ui_artifacts: UiArtifactRegistry,
) -> None:
    _scenario, handle = _build_scenario(qapp, qtbot, "chat.mixed-timeline")
    ui_artifacts.register(handle.root, name="chat-mixed-timeline")

    tool_toggles = _widgets_with_role(handle.root, "chat.tool-call.toggle-details")
    retry_toggles = _widgets_with_role(handle.root, "chat.connection-retry.toggle-details")

    assert {item_reference(widget) for widget in tool_toggles} == {
        "tool:profile:001",
        "tool:query:001",
    }
    assert len(retry_toggles) == 1
    assert item_reference(retry_toggles[0]) == "connection:001"
    assert all(widget.accessibleName() for widget in tool_toggles + retry_toggles)
    handle.cleanup()


def test_running_scenario_exposes_stop_contract(qapp: QApplication, qtbot: QtBot) -> None:
    _scenario, handle = _build_scenario(qapp, qtbot, "chat.running-with-attachments")
    view = handle.root
    assert isinstance(view, ThreadDetailView)

    # Flush deleteLater from the scenario's attachment chip refreshes so the
    # remove controls below reflect the settled widget tree.
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    assert view.composer.send_button.accessibleIdentifier() == "chat.composer.send-or-stop"
    # The scenario's draft holds attachments, so the one button queues rather than stops.
    assert view.composer.send_button.accessibleName() in {view.tr("Queue message"), view.tr("Preparing attachments")}
    assert view.composer.editor.isEnabled()

    remove_buttons = _widgets_with_role(view, "chat.composer.attachment.remove")
    assert {item_reference(button) for button in remove_buttons} == {
        str(Path("C:/xenix-synthetic/quarterly-sales.csv").resolve()),
        str(Path("C:/xenix-synthetic/regional-targets.xlsx").resolve()),
    }
    assert all(button.isEnabled() for button in remove_buttons)
    handle.cleanup()


def test_synthetic_scenario_capture_emits_structured_artifacts(
    qapp: QApplication,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    scenario, handle = _build_scenario(qapp, qtbot, "chat.mixed-timeline")
    destination = tmp_path / scenario.id

    manifest = capture_ui_artifacts(
        handle.root,
        destination,
        reason="scenario-contract-test",
        scenario_id=scenario.id,
        policy=CapturePolicy.SYNTHETIC,
    )

    assert manifest["scenario_id"] == scenario.id
    assert manifest["render_environment"]["font"]["resolved_family"] == scenario.font_family
    assert manifest["root_geometry"] is not None
    assert manifest["root_geometry"]["width"] == scenario.viewport_width
    assert {artifact["name"] for artifact in manifest["files"]} == {
        "actual.png",
        "tree.json",
    }
    assert (destination / "manifest.json").is_file()
    assert (destination / "actual.png").stat().st_size > 0
    handle.cleanup()


def test_capture_waits_for_queued_transitions_but_not_continuous_activity(qtbot: QtBot) -> None:
    root = QWidget()
    qtbot.addWidget(root)
    root.show()
    reveal = QVariantAnimation(root)
    activity = QVariantAnimation(root)
    for animation in (reveal, activity):
        animation.setStartValue(0.0)
        animation.setEndValue(1.0)
        animation.setDuration(150)
    activity.setLoopCount(-1)
    activity.start()
    QTimer.singleShot(0, reveal.start)

    settle_scenario(root, lambda: True)
    assert reveal.state() == QAbstractAnimation.State.Stopped and reveal.currentValue() == 1.0
    assert activity.state() == QAbstractAnimation.State.Running


def test_capture_applies_layout_invalidated_as_content_becomes_ready(qtbot: QtBot) -> None:
    root = QWidget()
    qtbot.addWidget(root)
    layout = QHBoxLayout(root)
    button = QPushButton("OCR")
    layout.addStretch()
    layout.addWidget(button)
    root.resize(700, 150)
    root.show()

    def status_ready() -> bool:
        button.setText("Set up local PaddleOCR")
        return True

    settle_scenario(root, status_ready)
    assert layout.geometry() == root.rect()
    assert button.width() == button.sizeHint().width()


def test_capture_rejects_readiness_reported_after_timeout(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    root = QWidget()
    qtbot.addWidget(root)
    root.show()
    now = 0.0
    monkeypatch.setattr("scripts.ui_lab.driver.monotonic", lambda: now)

    def late_signal() -> bool:
        nonlocal now
        now = 3.0
        return True

    with pytest.raises(TimeoutError):
        settle_scenario(root, late_signal, timeout_ms=2_000)


def test_batch_capture_cli_reconciles_registry_scenarios(tmp_path: Path) -> None:
    output = tmp_path / "artifacts"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.ui_lab.capture_all",
            "--output",
            str(output),
            "--scenario",
            "chat.empty",
            "--scenario",
            "chat.mixed-timeline",
        ],
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": "src"},
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["reconciled"] is True
    assert payload["complete"] is True
    assert set(payload["captured_scenarios"]) == {"chat.empty", "chat.mixed-timeline"}
    run_dir = output / payload["run_id"]
    assert (run_dir / "chat.empty" / "manifest.json").is_file()
    assert (run_dir / "chat.mixed-timeline" / "actual.png").is_file()
    assert (run_dir / "batch.json").is_file()
    assert json.loads((run_dir / "verification.json").read_bytes()) == payload

    # Check the persisted batch in a fresh process, without providing another output root.
    tree = run_dir / "chat.empty" / "tree.json"
    tree.write_bytes(b"!" + tree.read_bytes()[1:])
    verified = subprocess.run(
        [sys.executable, "-m", "scripts.ui_lab.capture_all", "--verify", str(run_dir)],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": "src"},
    )
    assert verified.returncode == 1, verified.stderr
    report = json.loads(verified.stdout)
    assert not report["complete"]
    assert "tree.json" in report["scenarios"]["chat.empty"]["invalid"]


@pytest.mark.parametrize("stage", ["configure", "build", "readiness", "capture"])
def test_batch_capture_records_the_failing_stage(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str,
) -> None:
    def fail(*_args: object, **_kwargs: object) -> Never:
        raise RuntimeError(f"synthetic {stage} failure")

    spec = get_scenario("chat.empty")
    if stage == "build":
        spec = replace(spec, build=fail)
    else:
        targets = {
            "configure": "configure_scenario_application",
            "readiness": "settle_scenario",
            "capture": "capture_ui_artifacts",
        }
        monkeypatch.setattr(capture_all, targets[stage], fail)
    monkeypatch.setattr(capture_all, "list_scenarios", lambda: (spec,))
    batch = capture_all.capture_all_scenarios(tmp_path, [spec.id])
    run = tmp_path / batch["run_id"]
    assert not batch["reconciled"]
    assert batch["failures"] == [{
        "scenario_id": spec.id, "stage": stage, "error": f"RuntimeError: synthetic {stage} failure",
    }]
    manifest = json.loads((run / spec.id / "manifest.json").read_bytes())
    assert manifest["reason"] == "scenario-capture-failure"
    assert manifest["stage"] == stage
    report = verify_captured_artifacts(run)
    assert "error" not in report
    assert not report["complete"] and not report["reconciled"]
    assert report["failures"] == batch["failures"]


@pytest.mark.parametrize("deleted", [False, True], ids=["probe-error", "window-deleted"])
def test_readiness_failure_survives_cleanup_and_the_batch_continues(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, deleted: bool,
) -> None:
    calls = 0

    def readiness() -> bool:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("first readiness check failed")
        return True

    root = QWidget()
    if deleted:
        QTimer.singleShot(0, root.deleteLater)
    handle = ScenarioHandle(root, readiness, lambda: None)
    broken = replace(get_scenario("chat.empty"), build=lambda _: handle)
    control = get_scenario("chat.mixed-timeline")
    monkeypatch.setattr(capture_all, "list_scenarios", lambda: (broken, control))

    batch = capture_all.capture_all_scenarios(tmp_path)

    assert calls == (0 if deleted else 1)
    message = "UI scenario root was deleted before it became ready" if deleted else "first readiness check failed"
    assert batch["failures"] == [{"scenario_id": broken.id, "stage": "readiness", "error": f"RuntimeError: {message}"}]
    assert batch["captured_scenarios"] == [control.id]
    assert not verify_captured_artifacts(tmp_path / batch["run_id"])["complete"]


def test_single_capture_rejects_missing_files_after_producer_returns(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "argv", ["ui-capture", "chat.empty", "--output", str(tmp_path)])
    monkeypatch.setattr(capture_cli, "capture_ui_artifacts", lambda *_args, **_kwargs: {})
    assert capture_cli.main() == 1


def test_batch_capture_prune_runs_removes_prior_runs(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(capture_all, "list_scenarios", lambda: (get_scenario("chat.empty"),))
    output = tmp_path / "artifacts"

    first = capture_all.capture_all_scenarios(output, ["chat.empty"])
    assert (output / first["run_id"] / "batch.json").is_file()

    second = capture_all.capture_all_scenarios(output, ["chat.empty"], prune_runs=True)

    assert not (output / first["run_id"]).exists()
    assert (output / second["run_id"] / "batch.json").is_file()


def test_prune_runs_only_removes_xenix_run_dirs(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(capture_all, "list_scenarios", lambda: (get_scenario("chat.empty"),))
    output = tmp_path / "artifacts"

    batch = capture_all.capture_all_scenarios(output, ["chat.empty"])
    genuine = output / batch["run_id"]

    matching_name = output / "20200101T000000000000Z"
    matching_name.mkdir(parents=True)
    (matching_name / "batch.json").write_text(
        json.dumps({"run_id": "20200101T000000000000Z"}), encoding="utf-8"
    )

    mismatched_run_id = output / "20200102T000000000000Z"
    mismatched_run_id.mkdir(parents=True)
    (mismatched_run_id / "batch.json").write_text(
        json.dumps({"run_id": "20200103T000000000000Z"}), encoding="utf-8"
    )

    no_batch_json = output / "20200104T000000000000Z"
    no_batch_json.mkdir()

    not_a_run_id = output / "keep-me"
    not_a_run_id.mkdir()

    pruned = capture_all.prune_run_directories(output)

    assert pruned == 2
    assert not genuine.exists()
    assert not matching_name.exists()
    assert mismatched_run_id.exists()
    assert no_batch_json.exists()
    assert not_a_run_id.exists()


def test_prune_runs_refuses_dangerous_roots() -> None:
    with pytest.raises(ValueError, match="Refusing to prune"):
        capture_all.prune_run_directories(Path.home())


def test_capture_verifier_reports_missing_artifacts(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(capture_all, "list_scenarios", lambda: (get_scenario("chat.empty"),))
    output = tmp_path / "artifacts"
    batch = capture_all.capture_all_scenarios(output, ["chat.empty"])
    run_dir = output / batch["run_id"]

    report = verify_captured_artifacts(run_dir)
    assert "error" not in report
    assert report["complete"] is True
    assert report["reconciled"] is True
    assert report["failures"] == []
    assert report["scenarios"]["chat.empty"]["complete"] is True

    (run_dir / "chat.empty" / "actual.png").unlink()
    report = verify_captured_artifacts(run_dir)
    assert "error" not in report
    assert report["complete"] is False
    assert report["scenarios"]["chat.empty"]["missing"] == ["actual.png"]


def test_verifier_reconciles_disk_evidence_independently_of_the_producer(
    qapp: QApplication, tmp_path: Path,
) -> None:
    batch = capture_all.capture_all_scenarios(tmp_path, ["chat.empty"])
    run = tmp_path / batch["run_id"]
    assert verify_captured_artifacts(run)["complete"]
    assert not verify_captured_artifacts(run, requested=["chat.empty", "chat.mixed-timeline"])["complete"]
    mutations: tuple[dict[str, object], ...] = (
        {"expected_scenarios": ["chat.empty", "chat.mixed-timeline"]},
        {"captured_scenarios": ["chat.empty", "chat.empty"]},
        {"failures": [{"scenario_id": "chat.empty", "stage": "capture", "error": "failed"}]},
        {"expected_scenarios": [], "captured_scenarios": []},
    )
    for mutation in mutations:
        (run / "batch.json").write_text(json.dumps(batch | mutation), encoding="utf-8")
        assert not verify_captured_artifacts(run)["complete"], mutation

    (run / "batch.json").write_text(json.dumps(batch), encoding="utf-8")
    folder = run / "chat.empty"
    manifest = folder / "manifest.json"
    original = manifest.read_bytes()
    manifest.write_text(json.dumps(json.loads(original) | {"scenario_id": "another.view"}), encoding="utf-8")
    assert not verify_captured_artifacts(run)["complete"]
    wrong_size = json.loads(original)
    wrong_size["root_geometry"]["width"] += 10
    manifest.write_text(json.dumps(wrong_size), encoding="utf-8")
    assert not verify_captured_artifacts(run)["complete"]
    manifest.write_bytes(original)
    image = folder / "actual.png"
    image.write_bytes(b"!" + image.read_bytes()[1:])
    report = verify_captured_artifacts(run)
    assert "error" not in report
    assert "actual.png" in report["scenarios"]["chat.empty"]["invalid"]


def test_recheck_requires_unique_ownership_ids_and_resolvable_layout_references(
    qapp: QApplication, tmp_path: Path,
) -> None:
    batch = capture_all.capture_all_scenarios(tmp_path, ["chat.empty"])
    run = tmp_path / batch["run_id"]
    assert verify_captured_artifacts(run)["complete"]
    folder = run / "chat.empty"
    original = (folder / "tree.json").read_bytes()
    manifest = json.loads((folder / "manifest.json").read_bytes())
    entry = next(item for item in manifest["files"] if item["name"] == "tree.json")
    for fault in ("duplicate", "missing", "wrong-kind"):
        tree = json.loads(original)
        root = tree["ownership"]
        if fault == "duplicate":
            root["children"][0]["node_id"] = root["node_id"]
        else:
            tree["layout"]["object_ref"] = "missing" if fault == "missing" else root["node_id"]
        entry["bytes"] = (folder / "tree.json").write_bytes(json.dumps(tree).encode())
        (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        report = verify_captured_artifacts(run)
        assert "error" not in report and not report["complete"], fault
        assert report["scenarios"]["chat.empty"]["invalid"] == ["tree.json"]


def test_recheck_rejects_scenarios_omitted_from_both_batch_lists(qapp: QApplication, tmp_path: Path) -> None:
    batch = capture_all.capture_all_scenarios(tmp_path, ["chat.empty", "chat.mixed-timeline"])
    run = tmp_path / batch["run_id"]
    (run / "notes").mkdir()
    assert verify_captured_artifacts(run)["complete"]
    batch["expected_scenarios"] = batch["captured_scenarios"] = ["chat.empty"]
    (run / "batch.json").write_text(json.dumps(batch), encoding="utf-8")
    report = verify_captured_artifacts(run)
    assert "error" not in report and not report["complete"]
    assert report["unexpected_scenarios"] == ["chat.mixed-timeline"]
    (run / "chat.mixed-timeline" / "manifest.json").unlink()
    orphaned = verify_captured_artifacts(run)
    assert "error" not in orphaned and not orphaned["complete"]
    assert orphaned["unexpected_scenarios"] == ["chat.mixed-timeline"]


def test_recheck_requires_every_declared_artifact(qapp: QApplication, tmp_path: Path) -> None:
    batch = capture_all.capture_all_scenarios(tmp_path, ["chat.empty"])
    run = tmp_path / batch["run_id"]
    folder = run / "chat.empty"
    manifest = folder / "manifest.json"
    content = json.loads(manifest.read_bytes())
    content["files"].append({"name": "qt.log", "bytes": 5})
    manifest.write_text(json.dumps(content), encoding="utf-8")
    assert not verify_captured_artifacts(run)["complete"]
    (folder / "qt.log").write_bytes(b"warn")
    assert not verify_captured_artifacts(run)["complete"]
    (folder / "qt.log").write_bytes(b"warn\n")
    assert verify_captured_artifacts(run)["complete"]
    content["files"].append({"name": "../batch.json", "bytes": (run / "batch.json").stat().st_size})
    manifest.write_text(json.dumps(content), encoding="utf-8")
    assert not verify_captured_artifacts(run)["complete"]
