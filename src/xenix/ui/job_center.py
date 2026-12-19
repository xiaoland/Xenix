from __future__ import annotations

from html import escape
from typing import TYPE_CHECKING, Protocol
import logging

from PySide6.QtCore import QEvent, QObject, QRunnable, QSignalBlocker, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QHideEvent, QShowEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
    QTextBrowser,
)

from ..exceptions import report_exception
from ..services.audit_contracts import CatalogScope, JobScope, ThreadScope
from ..services.audit_service import AuditQueryService
from .async_read import AsyncRead
from .motion import CatalogRows, PageStack, reveal
from .picker import Picker
from .design import (
    COLORS,
    GEOMETRY,
    apply_theme,
    inspector_page_layout,
    style_button,
    style_input,
    style_panel,
    style_scrollbar,
    style_table,
    style_text,
)
from .icons import icon
from .ocr_deployment_tasks import ocr_error_text, ocr_phase_text
from .semantic_identity import identify
from .widgets.task_log_view import TaskLogView
from ..services.job_scheduler import JobActions
from ..services.job_service import JobDomain, JobItem, JobQueryService, JobStatus

if TYPE_CHECKING:
    from ..services.ml_service import MLTaskDetails


class MLTaskReader(Protocol):
    def get_task_details(self, ml_task_id: int) -> MLTaskDetails: ...


JOB_POLL_INTERVAL_MS = 2_000
JOB_PAGE_SIZE = 50


class _JobLoadSignals(QObject):
    finished = Signal(int, object)


class _JobLoad(QRunnable):
    def __init__(
        self,
        service: JobQueryService,
        generation: int,
        domain: JobDomain | None,
        status: JobStatus | None,
        search: str,
        limit: int,
        scope: JobScope,
    ) -> None:
        super().__init__()
        self._service = service
        self._generation = generation
        self._domain = domain
        self._status = status
        self._search = search
        self._limit = limit
        self._scope = scope
        self.signals = _JobLoadSignals()

    def run(self) -> None:
        try:
            result: object = self._service.list_jobs(
                domain=self._domain,
                status=self._status,
                search=self._search,
                limit=self._limit,
                scope=self._scope,
            )
        except Exception as exc:
            logging.getLogger(__name__).exception("Background read failed")
            result = exc
        self.signals.finished.emit(self._generation, result)


class JobCenterView(QWidget):
    """Scoped job state and logs; domain services retain execution authority."""

    output_requested = Signal(int, int)
    thread_requested = Signal(int)

    def __init__(
        self,
        service: JobQueryService,
        *,
        scheduler: JobActions | None = None,
        ml_service: MLTaskReader | None = None,
        audit: AuditQueryService | None = None,
        thread_id: int | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        apply_theme(self, background=COLORS.subtle)
        identify(self, "workbench.jobs")
        self._service = service
        self._ml_service = ml_service
        self._audit = audit
        self._thread_id = thread_id
        self._focus_reference: str | None = None
        self._shown_reference: str | None = None
        self._has_outputs = False
        self._details_read = AsyncRead(self)
        self._details_read.loaded.connect(self._details_loaded)
        self._outputs_read = AsyncRead(self)
        self._outputs_read.loaded.connect(self._outputs_loaded)
        self._scheduler = scheduler
        self._thread_pool = QThreadPool(self)
        self._generation = 0
        self._limit = JOB_PAGE_SIZE
        self._load: _JobLoad | None = None
        self._load_pending = False
        self._active = False
        self._shutdown = False

        self._domain_filter = Picker(self)
        self._domain_filter.currentIndexChanged.connect(self._filters_changed)
        self._status_filter = Picker(self)
        self._status_filter.currentIndexChanged.connect(self._filters_changed)
        for combo in (self._domain_filter, self._status_filter):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._search = QLineEdit(self)
        style_input(self._search)
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._filters_changed)

        self._table = identify(QTableWidget(0, 1, self), "jobs.list")
        style_table(self._table, transient_scrollbar=True)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(GEOMETRY.inspector_record_height)
        self._table.horizontalHeader().hide()
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.itemClicked.connect(self._open_details)
        self._table.itemActivated.connect(self._open_details)

        self._summary = QLabel(self)
        self._summary.setWordWrap(True)
        style_text(self._summary, "caption")
        self._rows = CatalogRows(self._table, self._summary)
        self._cancel_button = QPushButton(self)
        self._cancel_button.clicked.connect(self._cancel_selected_job)
        self._retry_button = QPushButton(self)
        self._retry_button.clicked.connect(self._retry_selected_job)
        self._retry = AsyncRead(self)
        self._retry.loaded.connect(self._retry_finished)
        self._refresh_button = QPushButton(self)
        self._refresh_button.clicked.connect(self.refresh)
        self._back = QPushButton(self)
        self._back.setIcon(icon("ph.arrow-left"))
        self._back.clicked.connect(self._show_catalog)
        self._load_more_button = QPushButton(self)
        self._load_more_button.clicked.connect(self._load_more)
        self._load_more_button.setVisible(False)
        self._table.itemSelectionChanged.connect(self._update_action_buttons)
        self._detail = QTextBrowser(self)
        self._default_detail_height = self._detail.maximumHeight()
        style_panel(self._detail)
        style_scrollbar(self._detail.verticalScrollBar(), transient=True)
        self._detail.setMaximumHeight(175)
        self._logs = TaskLogView(self, transient_scrollbar=True)
        self._source = QLabel(self)
        self._source.setTextFormat(Qt.TextFormat.RichText)
        self._source.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self._source.setWordWrap(True)
        style_text(self._source, "caption")
        self._source.linkActivated.connect(self._open_source)
        self._outputs_button = QPushButton(self)
        self._outputs_button.clicked.connect(self._open_outputs)
        style_button(self._cancel_button, "destructive")
        style_button(self._retry_button, "primary")
        style_button(self._outputs_button, "primary")
        for button in (self._load_more_button, self._refresh_button, self._back):
            style_button(button, "quiet")

        self._catalog = QWidget(self)
        catalog = inspector_page_layout(self._catalog)
        filters = QHBoxLayout()
        filters.setSpacing(GEOMETRY.control_gap)
        filters.addWidget(self._domain_filter, 1)
        filters.addWidget(self._status_filter, 1)
        catalog.addLayout(filters)
        catalog.addWidget(self._search)
        catalog.addWidget(self._summary)
        catalog.addWidget(self._table, 1)
        catalog.addWidget(self._load_more_button)
        catalog.addStretch()
        self._detail_page = QWidget(self)
        detail = inspector_page_layout(self._detail_page)
        detail.addWidget(self._source)
        detail.addWidget(self._detail, 1)
        detail.addWidget(self._logs, 2)
        for button in (self._outputs_button, self._cancel_button, self._retry_button):
            detail.addWidget(button)
        self._view = PageStack(self)
        self._view.addWidget(self._catalog)
        self._view.addWidget(self._detail_page)
        self._view.currentChanged.connect(self._sync_view)
        self._back.hide()
        top = QHBoxLayout()
        self._context = QLabel(self)
        style_text(self._context, "caption")
        top.addWidget(self._context)
        top.addWidget(self._back)
        top.addStretch(1)
        top.addWidget(self._refresh_button)
        layout = inspector_page_layout(self, inset=True)
        layout.addLayout(top)
        layout.addWidget(self._view, 1)
        self.retranslate_ui()

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(JOB_POLL_INTERVAL_MS)
        self._refresh_timer.timeout.connect(self.refresh)

    def refresh(self) -> None:
        if self._shutdown or not self._active:
            return
        if self._load is not None:
            self._load_pending = True
            return
        load = _JobLoad(
            self._service,
            self._generation,
            self._domain_filter.currentData(),
            self._status_filter.currentData(),
            self._search.text(),
            self._limit + 1,
            CatalogScope.ALL if self._thread_id is None else ThreadScope(self._thread_id),
        )
        load.signals.finished.connect(self._on_loaded)
        self._load = load
        self._thread_pool.start(load)

    def _load_more(self) -> None:
        self._limit += JOB_PAGE_SIZE
        self._generation += 1
        self.refresh()

    def _filters_changed(self, *_args: object, reset: bool = False) -> None:
        self._generation += 1
        self._show_catalog()
        self._detail.clear()
        self._logs.clear()
        self._load_more_button.hide()
        self._rows.begin_filter(reset=reset)
        self._update_action_buttons()
        self._limit = JOB_PAGE_SIZE
        self.refresh()

    def _on_loaded(self, generation: int, result: object) -> None:
        self._load = None
        if generation != self._generation or not self._active:
            if self._active:
                self._load_pending = False
                self.refresh()
            return
        if isinstance(result, Exception):
            self._rows.end_filter(failed=True)
            self._summary.setText(self.tr("Jobs could not be loaded."))
            self._table.setVisible(self._table.rowCount() > 0)
            if self._view.currentWidget() is self._detail_page:
                self._detail.setPlainText(self._summary.text())
            self._load_pending = False
            self._refresh_timer.stop()
            report_exception(result)
            return
        elif isinstance(result, list):
            if not self._refresh_timer.isActive():
                self._refresh_timer.start()
            self._render_jobs(result)
            self._update_action_buttons()
        if self._load_pending:
            self._load_pending = False
            self.refresh()

    def _render_jobs(self, jobs: list[JobItem]) -> None:
        has_more = len(jobs) > self._limit
        jobs = jobs[: self._limit]
        filtering = self._rows.end_filter()
        previous_count = self._table.rowCount()
        changed: set[int] = set()
        selected = self._focus_reference or self._selected_reference()
        scrollbar = self._table.verticalScrollBar()
        scroll_position = scrollbar.value()
        self._table.blockSignals(True)
        self._table.setRowCount(len(jobs))
        self._table.setVisible(bool(jobs))
        selected_row = -1
        for row_index, job in enumerate(jobs):
            if filtering:
                previous = self._table.item(row_index, 0)
                if previous is None or previous.data(Qt.ItemDataRole.UserRole).reference != job.reference:
                    changed.add(row_index)
            kind = self._translated_kind(job.kind)
            status = self._translated_status(job.status)
            progress = ocr_phase_text(job.phase) if job.active else None
            item = QTableWidgetItem(f"{job.target}\n{kind}  {progress or status}")
            item.setData(Qt.ItemDataRole.UserRole, job)
            item.setToolTip(job.target)
            self._table.setItem(row_index, 0, item)
            if job.reference == selected:
                selected_row = row_index
        if selected_row >= 0:
            self._table.selectRow(selected_row)
        elif jobs:
            self._table.selectRow(0)
        if not filtering:
            scrollbar.setValue(scroll_position)
        self._table.blockSignals(False)
        if self._focus_reference is not None and selected_row >= 0:
            self._focus_reference = None
            self._open_details()
        elif self._view.currentWidget() is self._detail_page:
            if selected_row >= 0:
                self._show_details()
            else:
                self._show_catalog()
        self._update_action_buttons()
        active_count = sum(job.active for job in jobs)
        failed_count = sum(job.status is JobStatus.FAILED for job in jobs)
        if jobs:
            self._summary.setText(
                self.tr("%1 jobs, %2 active, %3 failed")
                .replace("%1", str(len(jobs)))
                .replace("%2", str(active_count))
                .replace("%3", str(failed_count))
            )
        else:
            filtered = bool(self._domain_filter.currentData() or self._status_filter.currentData() or self._search.text().strip())
            self._summary.setText(self.tr("No matching tasks.") if filtered else self.tr("No background tasks yet."))
        self._load_more_button.setVisible(has_more)
        if filtering:
            if jobs:
                self._rows.show_changes(changed)
            elif previous_count:
                reveal(self._summary)

    def _selected_job(self) -> JobItem | None:
        if not self._table.isEnabled():
            return None
        row = self._table.currentRow()
        item = self._table.item(row, 0) if row >= 0 else None
        value = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        return value if isinstance(value, JobItem) else None

    def _selected_reference(self) -> str | None:
        job = self._selected_job()
        return job.reference if job is not None else None

    def _update_action_buttons(self) -> None:
        job = self._selected_job()
        can_cancel = False
        can_retry = False
        if job is not None and self._scheduler is not None:
            capabilities = self._scheduler.capabilities(
                job.domain,
                job.raw_reference,
            )
            can_cancel = capabilities.can_cancel
            can_retry = capabilities.can_retry
        self._retry_button.setVisible(can_retry)
        self._retry_button.setEnabled(can_retry and not self._retry.busy)
        self._retry_button.setText(
            self.tr("Retry OCR preparation") if job and job.kind == "ocr_preparation" else self.tr("Retry")
        )
        self._cancel_button.setText(
            self.tr("Cancel OCR preparation") if job and job.kind == "ocr_preparation" else self.tr("Cancel")
        )
        self._cancel_button.setEnabled(can_cancel)
        source = self._source_thread(job)
        source_link = ""
        if job is not None and source is not None and source != self._thread_id:
            title = escape(job.thread_title or f"#{source}")
            source_link = f'<a href="origin" style="color:{COLORS.link}">{title}</a>'
        self._source.setText(source_link)
        self._source.setVisible(bool(source_link))
        can_open_outputs = (
            job is not None and job.domain is JobDomain.ML and source is not None
            and job.reference == self._shown_reference and self._has_outputs
        )
        self._outputs_button.setVisible(can_open_outputs)
        self._outputs_button.setEnabled(can_open_outputs)
        self._cancel_button.setVisible(can_cancel)

    @staticmethod
    def _source_thread(job: JobItem | None) -> int | None:
        return job.thread_id if job is not None and job.thread_title else None

    def _show_catalog(self) -> None:
        self._details_read.invalidate()
        self._outputs_read.invalidate()
        self._shown_reference = None
        self._has_outputs = False
        self._view.setCurrentWidget(self._catalog)

    def _open_details(self, *_args: object) -> None:
        self._view.setCurrentWidget(self._detail_page)
        self._show_details()
        self._update_action_buttons()

    def _cancel_selected_job(self) -> None:
        job = self._selected_job()
        if job is None or self._scheduler is None:
            return
        self._scheduler.request_cancel(job.domain, job.raw_reference)
        self.refresh()

    def _retry_selected_job(self) -> None:
        job, scheduler = self._selected_job(), self._scheduler
        if job is None or scheduler is None or self._retry.busy:
            return
        self._retry_button.setEnabled(False)
        # Retrying verifies each retained source snapshot before admission.
        self._retry.submit(lambda: scheduler.request_retry(job.domain, job.raw_reference))

    def _retry_finished(self, result: object) -> None:
        if isinstance(result, Exception):
            report_exception(result)
        elif result:
            self._show_catalog()
        self.refresh()

    def _show_details(self, *_args: object) -> None:
        job = self._selected_job()
        if job is None:
            self._detail.clear()
            self._logs.clear()
            return
        changed_job = self._shown_reference != job.reference
        if changed_job:
            self._logs.clear()
            self._has_outputs = False
            self._outputs_read.invalidate()
        self._shown_reference = job.reference
        ocr = job.kind == "ocr_preparation" or job.phase == "waiting_for_ocr" or bool(
            job.error_code and job.error_code.startswith("knowledge_ocr_")
        )
        self._logs.setVisible(not ocr)
        self._detail.setMaximumHeight(self._default_detail_height if ocr else 175)
        details = self.tr("Reference: %1\nDomain: %2\nType: %3\nTarget: %4\nStatus: %5\nPhase: %6\nUpdated: %7")
        values = (
            job.reference,
            self._translated_domain(job.domain),
            self._translated_kind(job.kind),
            job.target,
            self._translated_status(job.status),
            ocr_phase_text(job.phase) or job.phase.replace("_", " "),
            job.updated_at.astimezone().strftime("%Y-%m-%d %H:%M:%S"),
        )
        for index, value in enumerate(values, 1):
            details = details.replace(f"%{index}", value)
        error = ocr_error_text(job.error_code) or job.error_summary
        if error:
            details = self.tr("\nError: %1").replace("%1", error).strip() + "\n" + details
        if job.started_at:
            details += self.tr("\nStarted: {time}").format(time=job.started_at.astimezone().strftime("%Y-%m-%d %H:%M:%S"))
        if job.finished_at:
            details += self.tr("\nFinished: {time}").format(time=job.finished_at.astimezone().strftime("%Y-%m-%d %H:%M:%S"))
        self._detail.setPlainText(details)
        self._details_read.invalidate()
        if job.domain is JobDomain.ML and self._ml_service is not None:
            task_id = job.raw_reference
            self._details_read.submit(lambda: self._ml_service.get_task_details(task_id))
        else:
            self._logs.clear()
        source, audit = self._source_thread(job), self._audit
        if (job.domain is JobDomain.ML and source is not None and audit is not None
                and (changed_job or not self._outputs_read.busy)):
            self._outputs_read.submit(lambda: bool(audit.list_outputs(
                ThreadScope(source), task_id=job.raw_reference, limit=1,
            )))

    def set_thread_id(self, thread_id: int | None) -> None:
        if self._thread_id == thread_id:
            return
        self._thread_id = thread_id
        self._focus_reference = None
        with QSignalBlocker(self._search):
            self._search.clear()
        self._refresh_context()
        self._filters_changed(reset=True)

    def focus_task(self, task_id: int) -> None:
        self._focus_reference = f"ml:{task_id}"
        with QSignalBlocker(self._domain_filter), QSignalBlocker(self._status_filter), QSignalBlocker(self._search):
            self._domain_filter.setCurrentIndex(0)
            self._status_filter.setCurrentIndex(0)
            self._search.setText(f"ml:{task_id}")
        self._filters_changed(reset=True)

    def _details_loaded(self, result: object) -> None:
        if not self._active:
            return
        if isinstance(result, Exception):
            self._logs.clear()
            self._detail.append(self.tr("Task logs could not be loaded."))
            report_exception(result)
        else:
            self._logs.set_logs(result.logs)
        self._update_action_buttons()

    def _outputs_loaded(self, result: bool | Exception) -> None:
        if isinstance(result, Exception):
            self._has_outputs = False
            logging.getLogger(__name__).error("Could not check task results", exc_info=result)
        else:
            self._has_outputs = result
        self._update_action_buttons()

    def _open_source(self, _link: str) -> None:
        thread_id = self._source_thread(self._selected_job())
        if thread_id is not None and thread_id != self._thread_id:
            self.thread_requested.emit(thread_id)

    def _open_outputs(self) -> None:
        job = self._selected_job()
        thread_id = self._source_thread(job)
        if self._outputs_button.isEnabled() and job is not None and thread_id is not None:
            self.output_requested.emit(job.raw_reference, thread_id)

    def _translated_domain(self, domain: JobDomain) -> str:
        return {
            JobDomain.KNOWLEDGE: self.tr("Knowledge"),
            JobDomain.ML: self.tr("Machine learning"),
        }[domain]

    def _translated_status(self, status: JobStatus) -> str:
        return {
            JobStatus.QUEUED: self.tr("Queued"),
            JobStatus.RUNNING: self.tr("Running"),
            JobStatus.SUCCEEDED: self.tr("Succeeded"),
            JobStatus.FAILED: self.tr("Failed"),
            JobStatus.CANCELLED: self.tr("Cancelled"),
        }[status]

    def _translated_kind(self, kind: str) -> str:
        return {
            "import": self.tr("Import"),
            "ocr_preparation": self.tr("Prepare OCR"),
            "content_preparation": self.tr("Content preparation"),
            "index_build": self.tr("Index build"),
            "fit": self.tr("Model training"),
            "hyperparameter_tuning": self.tr("Parameter tuning"),
            "evaluate": self.tr("Evaluation"),
            "apply": self.tr("Apply model"),
        }.get(kind, kind.replace("_", " "))

    def retranslate_ui(self) -> None:
        selected_domain = self._domain_filter.currentData()
        selected_status = self._status_filter.currentData()
        domain_blocker = QSignalBlocker(self._domain_filter)
        status_blocker = QSignalBlocker(self._status_filter)
        self._domain_filter.clear()
        self._domain_filter.addItem(self.tr("All services"), None)
        self._domain_filter.addItem(self.tr("Knowledge"), JobDomain.KNOWLEDGE)
        self._domain_filter.addItem(self.tr("Machine learning"), JobDomain.ML)
        self._status_filter.clear()
        self._status_filter.addItem(self.tr("All statuses"), None)
        for status in JobStatus:
            self._status_filter.addItem(self._translated_status(status), status)
        self._restore_filter(self._domain_filter, selected_domain)
        self._restore_filter(self._status_filter, selected_status)
        domain_blocker.unblock()
        status_blocker.unblock()
        self._search.setPlaceholderText(self.tr("Search background tasks"))
        self._outputs_button.setText(self.tr("View results"))
        self._cancel_button.setText(self.tr("Cancel"))
        self._refresh_button.setText(self.tr("Refresh"))
        self._back.setText(self.tr("Task list"))
        self._load_more_button.setText(self.tr("Load more"))
        self._refresh_context()
        self._update_action_buttons()

    def _refresh_context(self) -> None:
        self._context.setText(self.tr("Application tasks"))
        self._context.setVisible(self._thread_id is None and self._view.currentWidget() is self._catalog)

    def _sync_view(self, _index: int) -> None:
        self._back.setVisible(self._view.currentWidget() is self._detail_page)
        self._refresh_context()

    @staticmethod
    def _restore_filter(combo: QComboBox, value: object) -> None:
        index = combo.findData(value)
        combo.setCurrentIndex(max(0, index))

    def showEvent(self, event: QShowEvent) -> None:
        self._active = True
        self.refresh()
        self._refresh_timer.start()
        super().showEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        self._active = False
        self._generation += 1
        self._details_read.invalidate()
        self._outputs_read.invalidate()
        self._refresh_timer.stop()
        super().hideEvent(event)

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()
            self.refresh()
        super().changeEvent(event)

    def shutdown(self) -> None:
        self._shutdown = True
        self._active = False
        self._generation += 1
        self._refresh_timer.stop()
        self._thread_pool.clear()
        self._thread_pool.waitForDone()
        self._details_read.shutdown()
        self._outputs_read.shutdown()
        self._retry.shutdown()


__all__ = ["JOB_PAGE_SIZE", "JOB_POLL_INTERVAL_MS", "JobCenterView"]
