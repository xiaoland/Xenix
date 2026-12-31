"""Translate job labels and project job summaries to user-facing descriptions."""

from PySide6.QtCore import QCoreApplication

from ..services.job_service import JobDomain, JobItem, JobStatus
from .ocr_deployment_tasks import ocr_error_text, ocr_phase_text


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


def job_outcome(job: JobItem) -> str:
    progress = ocr_phase_text(job.phase) if job.active else None
    error = ocr_error_text(job.error_code) or job.error_summary
    return "\n".join(filter(None, (progress or job_status(job.status), error)))


def job_timing(job: JobItem) -> str:
    lines = []
    if job.started_at:
        lines.append(QCoreApplication.translate("JobCenterView", "Started: {time}").format(
            time=job.started_at.astimezone().strftime("%Y-%m-%d %H:%M:%S"),
        ))
    if job.finished_at:
        lines.append(QCoreApplication.translate("JobCenterView", "Finished: {time}").format(
            time=job.finished_at.astimezone().strftime("%Y-%m-%d %H:%M:%S"),
        ))
    return "\n".join(lines)


def job_diagnostics(job: JobItem) -> str:
    return QCoreApplication.translate("JobCenterView", "Updated: {time}\nService: {service}\nPhase: {phase}\nReference: {reference}").format(
        time=job.updated_at.astimezone().strftime("%Y-%m-%d %H:%M:%S"), service=job_domain(job.domain),
        phase=job.phase, reference=job.reference,
    )
