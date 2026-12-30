"""Check persisted UI Lab evidence without constructing a widget or trusting the producer's verdict."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal, TypedDict

from pydantic import Field, TypeAdapter, ValidationError
from PySide6.QtGui import QImage

from xenix.ui.diagnostics.schema import ArtifactFile, UI_ARTIFACT_SCHEMA_VERSION, UiArtifactManifest, UiTreeArtifact


_ScenarioId = Annotated[str, Field(pattern=r"^[a-z0-9_-]+(\.[a-z0-9_-]+)+$")]
_REQUIRED_FILES = ("tree.json", "actual.png")
_SCENARIO_FILES = {"manifest.json", *_REQUIRED_FILES, "qt.log"}


class CaptureBatch(TypedDict):
    schema_version: Literal[1]
    run_id: str
    expected_scenarios: list[_ScenarioId]
    captured_scenarios: list[_ScenarioId]
    failures: list[dict[str, str]]
    reconciled: bool


class ScenarioVerification(TypedDict):
    complete: bool
    missing: list[str]
    empty: list[str]
    invalid: list[str]


class BatchVerification(CaptureBatch):
    complete: bool
    unexpected_scenarios: list[str]
    scenarios: dict[str, ScenarioVerification]


class InvalidBatch(TypedDict):
    complete: Literal[False]
    reconciled: Literal[False]
    error: str


_BATCH = TypeAdapter(CaptureBatch)
_MANIFEST = TypeAdapter(UiArtifactManifest)
_TREE = TypeAdapter(UiTreeArtifact)


def _references_resolve(tree: UiTreeArtifact) -> bool:
    kinds: dict[str, str] = {}
    nodes = [tree["ownership"]]
    while nodes:
        node = nodes.pop()
        key = node["node_id"]
        if not key or key in kinds or ("widget" in node) == ("layout" in node):
            return False
        kinds[key] = "widget" if "widget" in node else "layout"
        nodes.extend(node["children"])

    layouts = [tree["layout"]] if tree["layout"] is not None else []
    while layouts:
        layout = layouts.pop()
        if kinds.get(layout["object_ref"]) != "layout":
            return False
        for item in layout["items"]:
            if item["kind"] == "spacer":
                if "object_ref" in item or "child_layout" in item:
                    return False
                continue
            if "object_ref" not in item or kinds.get(item["object_ref"]) != item["kind"]:
                return False
            if "child_layout" in item:
                layouts.append(item["child_layout"])
    return True


def _valid_payload(data: bytes, entry: ArtifactFile, manifest: UiArtifactManifest) -> bool:
    geometry = manifest["root_geometry"]
    if len(data) != entry["bytes"] or geometry is None:
        return False
    if entry["name"] == "qt.log":
        return True
    if entry["name"] == "tree.json":
        tree = _TREE.validate_json(data, strict=True)
        root = tree["ownership"].get("widget")
        return (
            tree["schema_version"] == UI_ARTIFACT_SCHEMA_VERSION
            and root is not None
            and root["size"] == {"width": geometry["width"], "height": geometry["height"]}
            and _references_resolve(tree)
        )
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return False
    image = QImage.fromData(data)
    scale = manifest["render_environment"]["device_pixel_ratio"]
    return (
        not image.isNull()
        and image.width() == entry.get("pixel_width")
        and image.height() == entry.get("pixel_height")
        and abs(image.width() - geometry["width"] * scale) < 1
        and abs(image.height() - geometry["height"] * scale) < 1
    )


def verify_scenario(folder: Path, *, reason: str = "scenario-capture") -> ScenarioVerification:
    missing: list[str] = []
    empty: list[str] = []
    invalid: list[str] = []
    report: ScenarioVerification = {"complete": False, "missing": missing, "empty": empty, "invalid": invalid}
    manifest_path = folder / "manifest.json"
    if not manifest_path.is_file():
        missing.append(manifest_path.name)
        return report
    try:
        manifest = _MANIFEST.validate_json(manifest_path.read_bytes(), strict=True)
    except (OSError, ValidationError):
        invalid.append(manifest_path.name)
        return report

    declared = {entry["name"]: entry for entry in manifest["files"]}
    payloads = list(_REQUIRED_FILES)
    if "qt.log" in declared:
        payloads.append("qt.log")
    if (
        manifest["schema_version"] != UI_ARTIFACT_SCHEMA_VERSION
        or manifest["scenario_id"] != folder.name
        or manifest["reason"] != reason
        or manifest["policy"] != "synthetic"
        or len(declared) != len(manifest["files"])
        or declared.keys() - set(payloads)
    ):
        invalid.append(manifest_path.name)
    for name in payloads:
        path = folder / name
        if name not in declared or not path.is_file():
            missing.append(name)
            continue
        try:
            data = path.read_bytes()
            if not data:
                empty.append(name)
            elif not _valid_payload(data, declared[name], manifest):
                invalid.append(name)
        except (OSError, ValidationError):
            invalid.append(name)
    report["complete"] = not (missing or empty or invalid)
    return report


def verify_captured_artifacts(
    run_dir: Path, *, requested: list[str] | None = None,
) -> BatchVerification | InvalidBatch:
    """Reconcile the recorded selection and actual files, including after a batch is copied elsewhere."""
    try:
        batch = _BATCH.validate_json((run_dir / "batch.json").read_bytes(), strict=True)
    except (OSError, ValidationError) as exc:
        return {"complete": False, "reconciled": False, "error": f"Invalid batch.json: {exc}"}

    expected = batch["expected_scenarios"]
    captured = batch["captured_scenarios"]
    recorded = {path.parent.name for path in run_dir.glob("*/*") if path.name in _SCENARIO_FILES}
    reconciled = (
        batch["reconciled"]
        and not batch["failures"]
        and bool(expected)
        and sorted(recorded) == sorted(expected) == sorted(captured)
        and (requested is None or sorted(expected) == sorted(requested))
    )
    scenarios = {name: verify_scenario(run_dir / name) for name in captured}
    return {
        **batch,
        "reconciled": reconciled,
        "unexpected_scenarios": sorted(recorded.difference(expected)),
        "complete": reconciled and all(item["complete"] for item in scenarios.values()),
        "scenarios": scenarios,
    }
