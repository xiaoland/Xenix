"""Rich-text projections for result explanations, evidence and saved records."""

from __future__ import annotations

import html
import json

from PySide6.QtCore import QCoreApplication
from PySide6.QtGui import QFontDatabase

from ..services.audit_contracts import AuditDetail, AuditReference
from .design import COLORS, GEOMETRY


def result_explanation(detail: AuditDetail) -> str:
    summary = detail.summary
    body = ""
    if detail.explanations:
        interpretation = detail.explanations[0]
        label = QCoreApplication.translate("ResultsView", "Agent interpretation")
        body += _section(QCoreApplication.translate("ResultsView", "What the result means"), _paragraph(interpretation.text))
        body += f"<p style='margin:0; color:{COLORS.muted}'><small>{label}&emsp;{interpretation.created_at.astimezone():%Y-%m-%d %H:%M}</small></p>"
    if summary.rationale:
        body += _section(QCoreApplication.translate("ResultsView", "Why this approach"), _paragraph(summary.rationale))
    evidence = detail.evidence
    graph = evidence.get("analysis_graph", {})
    if graph.get("truncated") or graph.get("warnings"):
        body += _section(QCoreApplication.translate("ResultsView", "Limitations"), _record_fields(
            {
                key: graph[key]
                for key in ("row_count", "rendered_row_count", "truncated", "warnings")
                if key in graph
            }
        ))
    return body


def result_evidence(detail: AuditDetail) -> str:
    evidence = detail.evidence
    evaluation = evidence.get("evaluation", evidence)
    facts = {
        key: evaluation[key]
        for key in ("evaluation", "baseline_evaluation", "comparison", "split_facts", "error")
        if key in evaluation
    }
    inputs = ""
    roles = {
        "training input": QCoreApplication.translate("ResultsView", "Training input"),
        "apply input": QCoreApplication.translate("ResultsView", "Application input"),
        "model": QCoreApplication.translate("ResultsView", "Model"),
        "evaluation": QCoreApplication.translate("ResultsView", "Evaluation"),
        "recorded parent": QCoreApplication.translate("ResultsView", "Upstream dataset"),
        "input": QCoreApplication.translate("ResultsView", "Input"),
    }
    for item in detail.inputs:
        role = _text(roles.get(item.role, item.role)) + "&emsp;" if item.role else ""
        inputs += f"{_P}{role}{_evidence_link(item.reference, item.title)}</p>"
    if not detail.inputs:
        inputs += _P + QCoreApplication.translate("ResultsView", "No upstream inputs recorded.") + "</p>"
    source = {key: value for key, value in evidence.items() if key in {"source_file", "sheet", "operation"}}
    if source:
        inputs += _record_fields(source)
    inputs = _section(QCoreApplication.translate("ResultsView", "Inputs and source"), inputs)
    if detail.explanations:
        titles = {item.reference: item.title for item in detail.inputs}
        citations = [ref for ref in detail.explanations[0].evidence if ref not in titles]
        if citations:
            inputs += _section(
                QCoreApplication.translate("ResultsView", "Evidence cited in the interpretation"),
                "".join(f"{_P}{_evidence_link(ref, ref.key)}</p>" for ref in citations),
            )
    if facts:
        inputs += _section(QCoreApplication.translate("ResultsView", "Recorded evidence"), _record_fields(facts))
    for title, values in (
        (QCoreApplication.translate("ResultsView", "Submitted parameters"), detail.submitted_parameters),
        (QCoreApplication.translate("ResultsView", "Effective parameters"), detail.effective_parameters),
        (QCoreApplication.translate("ResultsView", "Selected tuning parameters"), detail.selected_parameters),
    ):
        if values is not None:
            inputs += _section(
                title, _record_fields(values) if values else _P + QCoreApplication.translate("ResultsView", "None") + "</p>",
            )
    return inputs


def result_record(detail: AuditDetail) -> str:
    body = ""
    if len(detail.explanations) > 1:
        history = ""
        for old in detail.explanations[1:]:
            history += f"{_P}{old.created_at.astimezone():%Y-%m-%d %H:%M}&emsp;{old.thread_id}<br>{_text(old.text)}</p>"
        body += _section(QCoreApplication.translate("ResultsView", "Earlier and other-conversation interpretations"), history)
    if detail.evidence:
        payload = _text(json.dumps(detail.evidence, ensure_ascii=False, indent=2, default=str))
        mono = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family()
        body += f"<p style='font-family: \"{mono}\"; white-space: pre-wrap'>{payload}</p>"
    return body


def _text(value: object) -> str:
    return html.escape(str(value)).replace("\n", "<br>")

def _record_fields(values: dict[str, object], *, indent: int = 0) -> str:
    names = {
        "evaluation": QCoreApplication.translate("ResultsView", "Evaluation"),
        "baseline_evaluation": QCoreApplication.translate("ResultsView", "Baseline evaluation"),
        "split_facts": QCoreApplication.translate("ResultsView", "Data split"),
        "test_rows": QCoreApplication.translate("ResultsView", "Test rows"),
        "train_rows": QCoreApplication.translate("ResultsView", "Training rows"),
        "row_count": QCoreApplication.translate("ResultsView", "Total rows"),
        "rendered_row_count": QCoreApplication.translate("ResultsView", "Rendered rows"),
        "truncated": QCoreApplication.translate("ResultsView", "Partial data"),
        "warnings": QCoreApplication.translate("ResultsView", "Limitations"),
        "error": QCoreApplication.translate("ResultsView", "Error"),
        "source_file": QCoreApplication.translate("ResultsView", "Source file"),
        "sheet": QCoreApplication.translate("ResultsView", "Worksheet"),
        "operation": QCoreApplication.translate("ResultsView", "Operation"),
    }
    rows = []
    margin = min(indent, 3) * GEOMETRY.control_gap
    for key, value in values.items():
        label = _text(names.get(key, key.replace('_', ' ')))
        heading = f"<span style='color:{COLORS.muted}'>{label}</span>"
        if isinstance(value, dict):
            rows.append(f"<p style='margin-left:{margin}px; margin-bottom:3px'>{heading}</p>")
            rows.append(_record_fields(value, indent=indent + 1))
            continue
        elif isinstance(value, list):
            rendered = "<br>".join(_text(item) for item in value)
        elif isinstance(value, bool):
            rendered = QCoreApplication.translate("ResultsView", "Yes") if value else QCoreApplication.translate("ResultsView", "No")
        elif value is None:
            rendered = QCoreApplication.translate("ResultsView", "None")
        else:
            rendered = _text(value)
        rows.append(
            f"<p style='margin-left:{margin}px; margin-bottom:8px'>{heading}<br>{rendered}</p>"
        )
    return "".join(rows)

def _evidence_link(reference: AuditReference, title: str) -> str:
    return f"<a style='color:{COLORS.link}' href='audit:{reference.kind}:{reference.id}'>{_text(title)}</a>"

_P = "<p style='margin-top:0; margin-bottom:6px'>"


def _paragraph(value: object) -> str:
    return f"{_P}{_text(value)}</p>"


def _section(title: str, content: str) -> str:
    # Section labels sit below the page title in size, weight and color so the result keeps the lead.
    return (
        f"<p style='margin-top:12px; margin-bottom:4px; font-size:12px; font-weight:600; color:{COLORS.muted}'>"
        f"{title}</p>{content}"
    )
