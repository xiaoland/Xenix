"""Version dispatch and bounded field validation for saved benchmark reports."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import json
from pathlib import Path
from typing import Any, Iterable, Literal, Mapping

from pydantic import BaseModel, ConfigDict, ValidationError


AGENT_REPORT_KIND = "xenix.agent_harness.cell"
CURRENT_REPORT_SCHEMA_VERSION = 6
LEGACY_REPORT_SCHEMA_VERSION = 4


class ReportPolicyError(ValueError):
    """A stable, content-free report rejection."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ReportQualification(StrEnum):
    QUALIFIED = "qualified"
    LEGACY_UNQUALIFIED = "legacy_unqualified"


@dataclass(frozen=True)
class LoadedAgentReport:
    """One bounded Agent report after version dispatch and validation."""

    schema_version: int
    qualification: ReportQualification
    payload: Mapping[str, Any]

    @property
    def case_id(self) -> str | None:
        value = self.payload.get("case_id")
        return value if isinstance(value, str) else None

    @property
    def run_id(self) -> str | None:
        value = self.payload.get("run_id")
        return value if isinstance(value, str) else None


def load_agent_report(path: Path) -> LoadedAgentReport:
    """Read one Agent report; schema v4 remains diagnostic-only."""

    payload = _load_json_object(path)
    schema_version = payload.get("schema_version")
    if schema_version == LEGACY_REPORT_SCHEMA_VERSION:
        _validate_legacy_identity(payload)
        return LoadedAgentReport(
            schema_version=LEGACY_REPORT_SCHEMA_VERSION,
            qualification=ReportQualification.LEGACY_UNQUALIFIED,
            payload=payload,
        )
    if schema_version not in (5, CURRENT_REPORT_SCHEMA_VERSION):
        raise ReportPolicyError("unsupported_report_schema")
    _validate_report(payload)
    return LoadedAgentReport(
        schema_version=schema_version,
        qualification=ReportQualification.QUALIFIED,
        payload=payload,
    )


def load_agent_reports(paths: Iterable[Path]) -> tuple[LoadedAgentReport, ...]:
    resolved = tuple(paths)
    if not resolved:
        raise ReportPolicyError("report_collection_size_invalid")
    return tuple(load_agent_report(path) for path in resolved)


class _PolicyFields(BaseModel):
    # Reports are local runner output. Validate what the policy consumes and let
    # diagnostics evolve without making old measurements unreadable.
    model_config = ConfigDict(strict=True, extra="ignore")


class _CheckFields(_PolicyFields):
    passed: bool


class _IntegrityFields(_PolicyFields):
    passed: bool


class _SemanticFields(_PolicyFields):
    verdict: Literal["pass", "partial", "fail", "inconclusive", "not_evaluated"]
    checks: list[_CheckFields]


class _JudgeFields(_PolicyFields):
    required: bool
    status: str
    verdict: Literal["pass", "partial", "fail", "inconclusive", "not_evaluated"]
    rubric_id: str | None = None
    rubric_sha256: str | None = None
    provider_model: str | None = None


class _BudgetFields(_PolicyFields):
    status: str
    policy: dict[str, Any]
    reported_subject_tokens: int
    exhaustion_reason: str | None = None


class _IdentityFields(_PolicyFields):
    fixture_sha256: str | None = None
    effective_settings_sha256: str | None = None
    embedding_settings_sha256: str | None = None
    judge_settings_sha256: str | None = None
    harness_variant: str | None = None


class _ReportFields(_PolicyFields):
    report_kind: Literal["xenix.agent_harness.cell"]
    case_id: str
    run_id: str
    provider_model: str
    execution_mode: Literal["headless", "headed"]
    run_status: str
    failure_kind: str | None = None
    semantic: _SemanticFields
    integrity: _IntegrityFields
    judge: _JudgeFields
    budget: _BudgetFields
    identity: _IdentityFields
    subject_metrics: dict[str, Any]


def _validate_legacy_identity(payload: Mapping[str, Any]) -> None:
    if not isinstance(payload.get("case_id"), str) or not isinstance(payload.get("run_id"), str):
        raise ReportPolicyError("legacy_report_identity_invalid")


def _validate_report(payload: Mapping[str, Any]) -> None:
    try:
        _ReportFields.model_validate(payload)
    except ValidationError as exc:
        raise ReportPolicyError("report_shape_invalid") from exc


def _load_json_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ReportPolicyError("report_json_invalid") from exc
    if not isinstance(value, dict):
        raise ReportPolicyError("report_json_invalid")
    return value
