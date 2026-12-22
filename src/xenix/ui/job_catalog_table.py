"""List job summaries and keep selection and scroll position across polls."""

from dataclasses import dataclass

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QAbstractItemView, QTableWidget, QTableWidgetItem, QWidget

from ..services.job_service import JobItem
from .design import GEOMETRY, style_table
from .job_presentation import job_kind, job_status
from .ocr_deployment_tasks import ocr_phase_text
from .semantic_identity import identify


@dataclass(frozen=True)
class JobRowsUpdate:
    kept_selection: bool
    changed_rows: set[int]


class JobCatalogTable(QTableWidget):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(0, 1, parent)
        identify(self, "jobs.list")
        style_table(self, transient_scrollbar=True)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(GEOMETRY.inspector_record_height)
        self.horizontalHeader().hide()
        self.horizontalHeader().setStretchLastSection(True)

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
                item = QTableWidgetItem(f"{job.target}\n{kind}  {progress or job_status(job.status)}")
                item.setData(Qt.ItemDataRole.UserRole, job)
                item.setToolTip(job.target)
                self.setItem(row, 0, item)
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
