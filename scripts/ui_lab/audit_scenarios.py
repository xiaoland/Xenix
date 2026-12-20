"""Deterministic evidence ports driving the production centers, without a runtime home."""

from dataclasses import replace
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

from PySide6.QtCore import QTranslator
from PySide6.QtWidgets import QApplication
from types import SimpleNamespace

from xenix.services.audit_contracts import (
    AuditDetail,
    AuditExplanation,
    AuditFile,
    AuditInput,
    AuditReference,
    AuditSummary,
    CatalogScope,
    ThreadScope,
)
from xenix.services.job_service import JobDomain, JobItem, JobStatus
from xenix.services.ml.contracts import TaskLogEntry
from xenix.ui.job_center import JobCenterView
from xenix.ui.results_view import ResultsView
from xenix.ui.workbench_inspector import WorkbenchInspector

from .contracts import ScenarioHandle, ScenarioSpec

NOW = datetime(2026, 9, 20, 8, 30, tzinfo=timezone.utc)


class SyntheticAudit:
    def __init__(self, variant="model-explained"):
        self.variant = variant
        self.fail = False
        self.details = self._base_evidence()
        if variant == "awaiting-interpretation":
            self.details["model:105"].explanations = []
        if variant == "history-incomplete":
            detail = self.details["model:105"]
            detail.summary.rationale = None
            detail.summary.thread_available = False
            detail.summary.thread_title = None
            detail.explanations = []
            detail.effective_parameters = None
            detail.files[0].available = False
        if variant == "wide-en":
            detail = self.details["model:105"]
            detail.summary.title = "Regional demand forecast"
            detail.summary.rationale = "Start with an interpretable baseline and a fixed holdout for fair comparison."
            detail.explanations[
                0
            ].text = "Average error on 20 held-out records is 12.4 units. Check high-error regions and recent promotions before using this forecast for purchasing. This does not establish future seasonal accuracy."

    @staticmethod
    def _base_evidence() -> dict[str, AuditDetail]:
        model = AuditSummary(
            reference=AuditReference(kind="model", id=105),
            title="区域需求预测（线性回归）",
            category="model",
            created_at=NOW,
            thread_id=201,
            thread_title="下季度备货计划",
            thread_available=True,
            task_id=103,
            status="succeeded",
            rationale="先建立易于理解的基线模型，判断历史销量能否帮助安排下季度备货。固定测试集，便于公平比较其他方法。",
        )
        dataset = AuditSummary(
            reference=AuditReference(kind="dataset", id=102),
            title="合并后的区域销量",
            category="dataset",
            created_at=NOW,
            thread_id=201,
            thread_title="下季度备货计划",
            thread_available=True,
            rationale="按月份和区域合并销量与库存，保留缺失标记以便检查。",
        )
        chart = AuditSummary(
            reference=AuditReference(kind="artifact", id=110),
            title="各区域销售趋势",
            category="chart",
            created_at=NOW,
            thread_id=201,
            thread_available=True,
            rationale="比较各区域销量趋势，帮助发现补货节奏的差异。",
        )
        return {
            "model:105": AuditDetail(
                summary=model,
                submitted_parameters={"test_size": 0.2},
                effective_parameters={"random_state": 42, "test_size": 0.2, "model": "linear_regression"},
                selected_parameters={"fit_intercept": True},
                inputs=[AuditInput(reference=dataset.reference, title=dataset.title, role="training input")],
                evidence={
                    "evaluation": {"evaluation": {"MAE": 12.4}, "split_facts": {"train_rows": 80, "test_rows": 20}}
                },
                files=[AuditFile(artifact_id=111, title="评估报告", available=True)],
                explanations=[
                    AuditExplanation(
                        id=501,
                        text="在保留的 20 条记录上，预测销量平均偏差约 12 件。这可作为备货参考，但不能保证未来月份同样准确。先检查高误差区域与近期促销，再决定是否用于采购。",
                        thread_id=201,
                        created_at=NOW,
                        evidence=[dataset.reference],
                    )
                ],
            ),
            "dataset:102": AuditDetail(
                summary=dataset,
                inputs=[
                    AuditInput(reference=AuditReference(kind="dataset", id=101), title="原始月度销售记录", role="sales")
                ],
                submitted_parameters={"join": "left", "keys": ["month", "region"]},
                evidence={"operation": "data.integrate"},
            ),
            "dataset:101": AuditDetail(
                summary=dataset.model_copy(
                    update={
                        "reference": AuditReference(kind="dataset", id=101),
                        "title": "原始月度销售记录",
                        "rationale": None,
                    }
                ),
                evidence={"source_file": "monthly-sales.xlsx", "sheet": "Sales"},
            ),
            "artifact:110": AuditDetail(
                summary=chart,
                inputs=[AuditInput(reference=dataset.reference, title=dataset.title)],
                evidence={
                    "analysis_graph": {
                        "row_count": 50000,
                        "rendered_row_count": 2000,
                        "truncated": True,
                        "warnings": ["展示仅覆盖前 2000 行；不代表完整分布。"],
                    }
                },
                files=[AuditFile(artifact_id=110, title="趋势图.svg", available=True)],
            ),
        }

    def list_outputs(self, scope, *, category="", search="", limit=50, task_id=None, membership=None):
        if self.fail:
            raise RuntimeError("Synthetic evidence read failed")
        if self.variant == "empty-and-error" or scope is CatalogScope.EMPTY:
            return []
        key = {"dataset-lineage": "dataset:102", "chart-limits": "artifact:110"}.get(self.variant, "model:105")
        items = [self.details[key].summary]
        if self.variant == "multiple-results":
            items += [self.details["artifact:110"].summary.model_copy(update={"task_id": 103})]
            items += [self.details["dataset:102"].summary]
        if self.variant == "referenced-result":
            items += [self.details["dataset:101"].summary.model_copy(update={"thread_id": 202, "membership": "referenced"})]
        elif scope is CatalogScope.ALL:
            items += [self.details["dataset:101"].summary]
        return [
            item.model_copy(deep=True)
            for item in items
            if (not category or item.category == category)
            and search.casefold() in item.title.casefold()
            and (task_id is None or item.task_id == task_id)
            and (membership is None or item.membership == membership)
        ][:limit]

    def get_detail(self, reference, *, thread_id=None):
        return self.details[reference.key].model_copy(deep=True)


class SyntheticJobs:
    def list_jobs(self, *, domain=None, status=None, search="", limit=50, scope=CatalogScope.ALL):
        base = JobItem(
            reference="ml:103",
            raw_reference=103,
            domain=JobDomain.ML,
            kind="fit",
            target="区域需求预测",
            status=JobStatus.SUCCEEDED,
            phase="completed",
            updated_at=NOW,
            thread_id=201,
            thread_title="下季度备货计划",
            started_at=NOW,
            finished_at=NOW,
        )
        items = [
            base,
            replace(
                base,
                reference="ml:104",
                raw_reference=104,
                kind="evaluate",
                status=JobStatus.RUNNING,
                phase="evaluating",
                finished_at=None,
            ),
            replace(
                base,
                reference="ml:106",
                raw_reference=106,
                status=JobStatus.FAILED,
                error_summary="目标列含缺失值，请检查输入数据。",
            ),
            replace(
                base,
                reference="knowledge:1",
                raw_reference=1,
                domain=JobDomain.KNOWLEDGE,
                kind="import",
                target="采购政策.pdf",
                thread_id=None,
                thread_title=None,
            ),
        ]
        return [
            item
            for item in items
            if (
                scope is CatalogScope.ALL
                or (isinstance(scope, ThreadScope) and item.thread_id == scope.thread_id)
            )
            and (domain is None or item.domain == domain)
            and (status is None or item.status == status)
            and search.casefold() in f"{item.reference} {item.target}".casefold()
        ][:limit]

    def get_task_details(self, task_id):
        return SimpleNamespace(
            logs=[
                TaskLogEntry(
                    timestamp=NOW.isoformat(), level="INFO", message=f"Task {task_id}: 已读取数据并记录执行参数。"
                )
            ],
            artifacts=[111] if task_id == 103 else [],
        )


def _translate(dialog, locale="zh_CN"):
    translator = QTranslator(dialog)
    catalog = Path(__file__).resolve().parents[2] / "src/xenix/translations" / f"xenix_{locale}.qm"
    if not translator.load(str(catalog)):
        raise RuntimeError(f"Missing compiled UI Lab translation: {catalog}")
    app = QApplication.instance()
    app.installTranslator(translator)
    dialog._scenario_translator = translator

    def stop():
        dialog.shutdown()
        app.removeTranslator(translator)

    return stop


def build_audit(_context, *, variant):
    view = ResultsView(service=SyntheticAudit(variant), preview=lambda *_: None, thread_id=201)
    if variant != "empty-and-error":
        reference = {
            "dataset-lineage": AuditReference(kind="dataset", id=102),
            "chart-limits": AuditReference(kind="artifact", id=110),
        }.get(variant, AuditReference(kind="model", id=105))
        view.focus_reference(reference)
    return ScenarioHandle(
        view,
        lambda: not view._list_loading and not view._detail_loading,
        _translate(view, "en_US" if variant == "wide-en" else "zh_CN"),
    )


def build_jobs(_context, *, variant):
    service = SyntheticJobs()
    view = JobCenterView(
        service, ml_service=service, thread_id=None if variant == "session-and-global" else 201,
    )
    if variant == "running-and-failed":
        view.focus_task(106)
    return ScenarioHandle(view, lambda: view._load is None and not view._details_read.busy, _translate(view))


AUDIT_SCENARIOS = tuple(
    ScenarioSpec(
        id=f"audit.{variant}",
        title=f"Audit ({variant})",
        description="Production result details with synthetic recorded evidence.",
        viewport_width=280 if variant == "compact-zh" else 420 if variant == "wide-en" else 330,
        viewport_height=600 if variant == "compact-zh" else 800 if variant == "wide-en" else 740,
        font_family="Microsoft YaHei",
        locale_name="en_US" if variant == "wide-en" else "zh_CN",
        build=partial(build_audit, variant=variant),
    )
    for variant in (
        "model-explained",
        "dataset-lineage",
        "chart-limits",
        "awaiting-interpretation",
        "history-incomplete",
        "empty-and-error",
        "compact-zh",
        "wide-en",
    )
) + tuple(
    ScenarioSpec(
        id=f"jobs.{variant}",
        title=f"Background tasks ({variant})",
        description="Production Job Center with scoped synthetic tasks and logs.",
        viewport_width=330,
        viewport_height=740,
        font_family="Microsoft YaHei",
        locale_name="zh_CN",
        build=partial(build_jobs, variant=variant),
    )
    for variant in ("session-and-global", "running-and-failed")
)


def build_navigation(_context):
    service = SyntheticJobs()
    audit = SyntheticAudit()
    artifacts = SimpleNamespace(resolve_uri=lambda _uri: SimpleNamespace(
        absolute_path="report.txt", mime_type="text/plain",
    ))
    root = WorkbenchInspector(
        audit, artifacts, SimpleNamespace(),
        lambda owner: JobCenterView(service, ml_service=service, audit=audit, parent=owner),
    )
    root.set_context(thread_id=201, project_id=None)
    root.task_results_requested.connect(lambda task_id, _thread: root.show_task_results(task_id))
    root.task_requested.connect(lambda task_id, _thread: root.show_task(task_id))
    root.show_task(103)
    jobs = root._jobs_view
    return ScenarioHandle(
        root, lambda: jobs._load is None and not jobs._details_read.busy and not jobs._outputs_read.busy, _translate(root),
    )


AUDIT_SCENARIOS += (
    ScenarioSpec(
        id="centers.navigation",
        title="Center navigation",
        description="Production inspector routes background tasks to their results and back.",
        viewport_width=330,
        viewport_height=740,
        font_family="Microsoft YaHei",
        locale_name="zh_CN",
        build=build_navigation,
    ),
)
