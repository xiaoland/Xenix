"""List job summaries and keep selection and scroll position across polls."""

from dataclasses import dataclass

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QTableWidgetItem, QWidget

from ..services.job_service import JobItem
from .design import COLORS
from .icons import icon
from .inspector_catalog import InspectorList
from .job_presentation import job_kind, job_status
from .ocr_deployment_tasks import ocr_phase_text


@dataclass(frozen=True)
class JobRowsUpdate:
    kept_selection: bool
    changed_rows: set[int]


class JobCatalogTable(InspectorList):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent, "jobs.list")

    def replace_jobs(self, jobs: list[JobItem], selected: str | None, *, filtering: bool) -> JobRowsUpdate:
        changed: set[int] = set()
        scrollbar = self.verticalScrollBar()
        scroll_position = scrollbar.value()
        selected_row = -1
        with QSignalBlocker(self):
            self.setRowCount(len(jobs))
            self.setVisible(bool(jobs))
            for row, job in enumerate(jobs):
                previous = self.item(row, 0) if filtering else None
                if filtering and (previous is None or previous.data(Qt.ItemDataRole.UserRole).reference != job.reference):
                    changed.add(row)
                kind = job_kind(job.kind)
                progress = ocr_phase_text(job.phase) if job.active else None
                status = progress or job_status(job.status)
                glyph = {"fit": "ph.cube", "evaluate": "ph.chart-line", "import": "ph.file-arrow-up"}.get(
                    job.kind, "ph.list-bullets",
                )
                title = QTableWidgetItem(icon(glyph), f"{job.target}\n{kind}  {job.updated_at.astimezone():%H:%M:%S}")
                title.setData(Qt.ItemDataRole.UserRole, job)
                title.setToolTip(f"{job.target}\n{kind}  {status}  {job.updated_at.astimezone():%m-%d %H:%M:%S}")
                self.setItem(row, 0, title)
                state = QTableWidgetItem(job_status(job.status))
                state.setForeground(QColor(COLORS.muted))
                state.setToolTip(status)
                self.setItem(row, 1, state)
                if job.reference == selected:
                    selected_row = row
            if jobs:
                self.selectRow(max(0, selected_row))
            if not filtering:
                scrollbar.setValue(scroll_position)
        return JobRowsUpdate(selected_row >= 0, changed)

    def selected_job(self) -> JobItem | None:
        if not self.isEnabled():
            return None
        row = self.currentRow()
        item = self.item(row, 0) if row >= 0 else None
        value = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        return value if isinstance(value, JobItem) else None
