"""Translate job labels and project job summaries to user-facing descriptions."""

import html
import re

from PySide6.QtCore import QCoreApplication

from ..services.job_service import JobDomain, JobItem, JobStatus
from .ocr_deployment_tasks import ocr_error_text, ocr_phase_text


_FIELD = re.compile(r"^([^:：]{1,24})[:：]\s*(.*)$")


def job_description_html(job: JobItem, *, label_color: str) -> str:
    """Lay the task facts out as label and value columns instead of a raw text dump."""
    lines = job_description(job).splitlines()
    error = ocr_error_text(job.error_code) or job.error_summary
    error_count = len(error.strip().splitlines()) if error else 0
    error_lines, rest = lines[:error_count], lines[error_count:]
    if len(rest) >= 7:
        # Lead with what the user acts on: outcome, kind, subject and timing; identifiers last.
        reference, domain, kind, target, status, phase, updated = rest[:7]
        rest = [status, kind, target, *rest[7:], updated, phase, domain, reference]
    rows = []
    for line in [*error_lines, *rest]:
        match = _FIELD.match(line.strip())
        if match is None:
            rows.append(f"<tr><td colspan='2'>{html.escape(line)}</td></tr>")
            continue
        label, value = (html.escape(part) for part in match.groups())
        rows.append(
            f"<tr><td style='color:{label_color}; padding:2px 12px 2px 0'>{label}</td>"
            f"<td style='padding:2px 0'>{value}</td></tr>"
        )
    return f"<table cellspacing='0' cellpadding='0'>{''.join(rows)}</table>"


def job_domain(domain: JobDomain) -> str:
    return {
        JobDomain.KNOWLEDGE: QCoreApplication.translate("JobCenterView", "Knowledge"),
        JobDomain.ML: QCoreApplication.translate("JobCenterView", "Machine learning"),
    }[domain]


def job_status(status: JobStatus) -> str:
    return {
        JobStatus.QUEUED: QCoreApplication.translate("JobCenterView", "Queued"),
        JobStatus.RUNNING: QCoreApplication.translate("JobCenterView", "Running"),
        JobStatus.SUCCEEDED: QCoreApplication.translate("JobCenterView", "Succeeded"),
        JobStatus.FAILED: QCoreApplication.translate("JobCenterView", "Failed"),
        JobStatus.CANCELLED: QCoreApplication.translate("JobCenterView", "Cancelled"),
    }[status]


def job_kind(kind: str) -> str:
    return {
        "import": QCoreApplication.translate("JobCenterView", "Import"),
        "ocr_preparation": QCoreApplication.translate("JobCenterView", "Prepare OCR"),
        "content_preparation": QCoreApplication.translate("JobCenterView", "Content preparation"),
        "index_build": QCoreApplication.translate("JobCenterView", "Index build"),
        "fit": QCoreApplication.translate("JobCenterView", "Model training"),
        "hyperparameter_tuning": QCoreApplication.translate("JobCenterView", "Parameter tuning"),
        "evaluate": QCoreApplication.translate("JobCenterView", "Evaluation"),
        "apply": QCoreApplication.translate("JobCenterView", "Apply model"),
    }.get(kind, kind.replace("_", " "))


def job_description(job: JobItem) -> str:
    details = QCoreApplication.translate("JobCenterView", "Reference: %1\nDomain: %2\nType: %3\nTarget: %4\nStatus: %5\nPhase: %6\nUpdated: %7")
    values = (
        job.reference,
        job_domain(job.domain),
        job_kind(job.kind),
        job.target,
        job_status(job.status),
        ocr_phase_text(job.phase) or job.phase.replace("_", " "),
        job.updated_at.astimezone().strftime("%Y-%m-%d %H:%M:%S"),
    )
    for index, value in enumerate(values, 1):
        details = details.replace(f"%{index}", value)
    error = ocr_error_text(job.error_code) or job.error_summary
    if error:
        details = QCoreApplication.translate("JobCenterView", "\nError: %1").replace("%1", error).strip() + "\n" + details
    if job.started_at:
        details += QCoreApplication.translate("JobCenterView", "\nStarted: {time}").format(time=job.started_at.astimezone().strftime("%Y-%m-%d %H:%M:%S"))
    if job.finished_at:
        details += QCoreApplication.translate("JobCenterView", "\nFinished: {time}").format(time=job.finished_at.astimezone().strftime("%Y-%m-%d %H:%M:%S"))
    return details
