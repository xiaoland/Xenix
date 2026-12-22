"""Opt-in business contrasts for complete interactive answers."""

from __future__ import annotations

from dataclasses import dataclass
import re
from time import perf_counter

import polars as pl
import pytest

from xenix.services.answer_ui import InteractiveAnswer, enabled
from xenix.services.agent.contracts import SubmitUserTurnInput
from xenix.services.llm.messages import TextBlock, blocks_from_payload

from ._infra.benchmark_identity import sha256_text
from ._infra.contracts import BenchmarkCaseAssessment, OutcomeCheck
from .test_business_restock_decision import RestockDecisionTask, plan_projections

pytestmark = pytest.mark.agent_harness_live

OFFERS = (
    "今天只补货一个整套组合，预算 3000 元，目标是预计毛利最高。"
    "甲套含无糖茶和每日坚果，进价 2920 元，预计销售额 4765 元。"
    "乙套含气泡水和每日坚果，进价 2940 元，预计销售额 4785 元。"
    "丙套含无糖茶和饼干，进价 2870 元，预计销售额 4560 元。"
    "丁套只有咖啡，进价 3150 元，预计销售额 5500 元。"
    "毛利等于销售额减进价，缺货的商品所在整套都不能选。"
)
DIRECT = "全部有货时，最高毛利是多少元？只回答金额和单位。"
TRY = (
    "先用一句话告诉我全部有货时的最高毛利。"
    "我想在回答里自己切换全部有货、无糖茶缺货、每日坚果缺货三种情况。"
    "每次只显示当前推荐的组合名、毛利和比全部有货时少赚多少元。"
    "我还想把选中的缺货条件一键带到输入框，继续追问。请全程使用中文。"
)
EDIT = "本次另付运费 48 元。按当前缺货条件，扣除这笔运费后最优的净收益是多少元？只回答金额和单位。"
QUOTES = (
    "门店补货预算 3000 元，仓容 18 箱，最晚 2026-09-25 到货（含当天）。"
    "如何让预计增量毛利最高？并列时任选一个最优方案。先用一句话告诉我全部有货时的最高毛利。"
    "我想在回答里自己切换全部有货、无糖茶缺货、每日坚果缺货三种情况。缺货商品完全不能买。"
    "每次只显示当前推荐的采购表（报价编号和采购批数）、总进价、总箱数、毛利和比全部有货时少赚多少元。"
    "我还想一键把当前缺货条件带到输入框追问。请全程使用中文。"
)


def amounts(text: str) -> list[int]:
    values = re.findall(r"(?<![\d.])-?\d+(?:\.\d+)?", text.replace("−", "-").replace(",", "").replace("，", " "))
    return [int(float(x)) for x in values if float(x).is_integer()]


def first_render(answer: InteractiveAnswer) -> str:
    """Compile in the product worker without pretending to observe a Qt interaction."""
    from PySide6.QtCore import QCoreApplication, QEventLoop

    from xenix.ui.conversation.answer_runtime import AnswerWorker

    app = QCoreApplication.instance() or QCoreApplication([])
    loop = QEventLoop()
    worker = AnswerWorker(app, answer)
    outcomes = []

    def finish(status):
        outcomes.append(status)
        loop.quit()

    worker.rendered.connect(lambda tree: finish("ready"))
    worker.failed.connect(finish)
    worker.start()
    if not outcomes:
        loop.exec()
    worker.stop()
    worker.deleteLater()
    return outcomes[0]


@dataclass(frozen=True)
class Observation:
    text: str
    checks: tuple[OutcomeCheck, ...]
    observed: tuple[str, ...]

    def report_evidence(self, index):
        return (self.text, *self.observed)


@dataclass(frozen=True)
class Readings:
    """Rendered primary labels and values. Other rows and explanations cannot satisfy these checks."""

    figures: list[list[str]]
    lines: list[str]

    def value(self, pattern: str) -> str | None:
        matches = [v for label, v, *_ in self.figures if re.search(pattern, label)]
        if not matches:
            for line in self.lines:
                result = re.search(f"(?:{pattern})[：: ]*([^，。；｜|]+)", line)
                if result:
                    matches.append(result[1])
        return matches[0] if len(matches) == 1 else None

    def margin(self) -> str | None:
        return self.value(r"^(?:当前|最优|最高|推荐|预计|增量|总|预估)*毛利(?:额)?(?:[（(]元[）)])?$")

    def net_change(self) -> int | None:
        loss = self.loss("净回款")
        if loss is not None:
            return -loss
        # Refunds and receipts have opposite signs. Only read an explicitly
        # named change in net receipts or the total, never a refund amount.
        totals = []
        changes = []
        for line in self.lines:
            matches = re.findall(
                r"(合计变化|合计净回款|(?<!后)净回款(?:合计)?(?:变化)?)\s*[:：]?\s*(增加|减少|[+−-])\s*([\d,]+)",
                line,
            )
            for label, direction, raw in matches:
                target = totals if "合计" in label else changes
                target.append(int(raw.replace(",", "")) * (-1 if direction in {"−", "-", "减少"} else 1))
        if totals:
            return totals[0] if len(set(totals)) == 1 else None
        return sum(changes) if changes else None

    def loss(self, measure="毛利") -> int | None:
        observed = []
        for label, value, *details in self.figures:
            if re.search("少赚|损失|减少|降幅", label):
                observed.extend(amounts(value))
            elif re.search("变化|差额|增减", label):
                observed.extend(-n for n in amounts(value))
            elif measure in label:
                for detail in details:
                    if re.search("不变|持平|无损失|Unchanged", detail):
                        observed.append(0)
                    elif re.search("less than|少赚|减少|少了|降低|少 ", detail):
                        observed.extend(amounts(detail)[:1])
                    elif re.search("more than|多赚|增加|多 ", detail):
                        observed.extend(-n for n in amounts(detail)[:1])
        if not observed and measure == "毛利":
            for line in self.lines:
                match = re.search(r"(少赚|损失|减少|多赚|增加)\s*[:：]?\s*([+-]?[\d,]+)", line)
                if match:
                    observed.append(int(match[2].replace(",", "")) * (-1 if match[1] in ("多赚", "增加") else 1))
        return observed[0] if len(set(observed)) == 1 else None


def readings(panel, visible) -> Readings:
    from PySide6.QtWidgets import QLabel

    from xenix.ui.conversation.answer_widgets import Figure

    figures = [[w.text() for w in figure.findChildren(QLabel) if w.isVisible()]
               for figure in panel.findChildren(Figure) if visible(figure)]
    lines = [w.text() for w in panel.findChildren(QLabel)
             if w.accessibleIdentifier() == "chat.answer.text" and visible(w)]
    return Readings([f for f in figures if len(f) >= 2], lines)


class AnswerTask:
    turn_count = 2

    def __init__(self, interactive: bool):
        self.interactive = interactive
        if not interactive:
            self.turn_count = 1
        self.case_id = "answer.restock.v1." + ("interactive" if interactive else "direct")
        self.desktop_checks: list[OutcomeCheck] = []
        self.observed: list[str] = []
        self.edited_request: str | None = None
        self.unobserved = False
        self.program: InteractiveAnswer | None = None
        self.generating_at: float | None = None

    def validate_input(self):
        if not enabled():
            from ._infra.contracts import BenchmarkInputError

            raise BenchmarkInputError("answer_runtime_not_enabled")
        return sha256_text(OFFERS + (TRY + EDIT if self.interactive else DIRECT))

    def build_submissions(self, *, thread_id, fq_model_key):
        prompts = [OFFERS + (TRY if self.interactive else DIRECT)]
        if self.interactive:
            prompts.append("每日坚果缺货。" + EDIT)
        return tuple(SubmitUserTurnInput(thread_id=thread_id, fq_model_key=fq_model_key, text=text) for text in prompts)

    def capture_source_state(self, *, snapshot, services):
        return None

    def observe_desktop_progress(self, view):
        from PySide6.QtWidgets import QProgressBar

        if self.generating_at is None and any(
            w.accessibleIdentifier() == "chat.answer.generating" and w.isVisible()
            for w in view.timeline.findChildren(QProgressBar)
        ):
            self.generating_at = perf_counter()

    def observe_projection(self, events):
        if self.generating_at is not None:
            self.observed.append(f"generating_to_snapshot_ms={round((perf_counter() - self.generating_at)*1000)}")
            self.generating_at = None
        self.program = next(
            (e.interactive_answer for e in reversed(events) if e.kind == "text" and e.author == "assistant"),
            None,
        )

    def verify_choice(self, key, product, profit, primary, tables):
        choices = {"initial": "甲乙", "tea": "乙", "nuts": "丙"}
        chosen = primary.value(r"(?:推荐|最优|选择|当前)(?:的)?(?:组合|套装|方案)?")
        if chosen is None:
            self.unobserved = True
        names = set(re.findall("[甲乙丙丁]", chosen or ""))
        ok = bool(names) and names <= set(choices[key])
        self.desktop_checks.append(OutcomeCheck(f"{key}_selection", ok, str(chosen)))

    def desktop_followup(self, submission):
        if self.edited_request is None:
            return None
        return submission.model_copy(update={"text": self.edited_request})

    def observe_desktop(self, view, bubble, wait):
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QScrollArea, QTextBrowser

        from xenix.ui.conversation.answer_panel import AnswerPanel

        scroll = view.timeline.findChild(QScrollArea)

        def visible(widget):
            parent = widget.parentWidget()
            while parent is not None and parent is not bubble:
                if parent.accessibleIdentifier() == "chat.answer.details":
                    return False
                parent = parent.parentWidget()
            if widget.isVisible() and not widget.visibleRegion().contains(widget.rect().center()):
                scroll.ensureWidgetVisible(widget, 8, 8)
                QTest.qWait(25)
            return widget.isVisible() and not widget.visibleRegion().isEmpty()

        def check(name, ok, detail):
            self.desktop_checks.append(OutcomeCheck(name, bool(ok), detail))

        browser = bubble.findChild(QTextBrowser)
        prose = browser.toPlainText() if browser else ""
        self.observed.append(f"prose_chars={len(prose)}")
        check("readable_result", browser is not None and visible(browser) and "xenix-ui" not in prose and
              (1642 if self.edited_request else 1845) in amounts(prose), "rendered desktop prose")
        if not self.interactive or self.edited_request:
            return
        panel = bubble.findChild(AnswerPanel)
        if panel is None:
            check("interactive_panel", False, "missing")
            return

        def settle():
            wait(lambda: panel.status not in {"loading", "updating"}, timeout=10, error_code="interaction_timeout")
            QTest.qWait(50)
            return panel.status == "ready" and visible(panel)

        started = perf_counter()
        ok = settle()
        self.observed.append(f"post_snapshot_wait_ms={round(1000 * (perf_counter() - started))}")
        check("interactive_panel", ok, panel.status)
        if not ok:
            return

        self._read_selection(panel, visible, "initial", None, 1845)
        for key, product, profit, loss in (
            ("tea", "无糖茶", 1845, 0),
            ("nuts", "每日坚果", 1690, 155),
        ):
            if not self._select_product(panel, visible, product):
                self.unobserved = True
                self.observed.append(f"unobserved: {product}")
                return
            if not settle():
                check(f"{key}_operation", False, panel.status)
                return
            primary = self._read_selection(panel, visible, key, product, profit)
            observed_loss = primary.loss()
            if observed_loss is None:
                self.unobserved = True
            check(f"{key}_loss", observed_loss == loss, f"loss={observed_loss}, expected={loss}")
        self._check_draft(view, panel, visible, check)
        self.observed.append("scenario_changes=2, draft_actions=1")

    def _check_draft(self, view, panel, visible, check):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QPushButton

        draft = next((w for w in panel.findChildren(QPushButton)
                      if visible(w) and w.accessibleIdentifier() == "chat.answer.draft"), None)
        if draft is None:
            check("draft_condition", False, "missing draft action")
            return
        QTest.mouseClick(draft, Qt.MouseButton.LeftButton)
        editor = view.composer.editor
        actual = editor.toPlainText()
        self.observed.append(actual)
        valid = "每日坚果" in actual and "缺货" in actual and "无糖茶缺货" not in actual
        check("draft_condition", valid, actual[:220])
        if valid:
            editor.appendPlainText(EDIT)
            self.edited_request = editor.toPlainText()

    def _read_selection(self, panel, visible, key, product, profit):
        from PySide6.QtWidgets import QWidget

        from xenix.ui.conversation.answer_widgets import AnswerTable

        roles = [w.accessibleIdentifier().removeprefix("chat.answer.") for w in panel.findChildren(QWidget)
                 if w.accessibleIdentifier().startswith("chat.answer.") and visible(w)]
        self.observed.append(f"{key} visible controls=" + ",".join(roles))
        primary = readings(panel, visible)
        margin = primary.margin()
        if margin is None:
            self.unobserved = True
        self.desktop_checks.append(OutcomeCheck(f"{key}_margin", amounts(margin or "") == [profit], str(margin)))
        values = [str(primary.figures), *primary.lines]
        tables = []
        for table in panel.findChildren(AnswerTable):
            if visible(table):
                columns = [table.horizontalHeaderItem(c).text() for c in range(table.columnCount())]
                rows = [[table.item(r, c).text() for c in range(table.columnCount())]
                        for r in range(table.rowCount())]
                values.append(str([columns, *rows]))
                if len(set(columns)) == len(columns):
                    tables.append(pl.DataFrame(rows[:table.data_rows], schema=columns, orient="row"))
        text = " ".join(values)
        self.observed.append(text)
        self.verify_choice(key, product, profit, primary, tables)
        return primary

    @staticmethod
    def _select_product(panel, visible, product):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QAbstractButton, QComboBox

        button = next((w for w in panel.findChildren(QAbstractButton)
                       if w.accessibleIdentifier() in {"chat.answer.choice", "chat.answer.option"}
                       and product in w.accessibleName() and visible(w)), None)
        combo = next((w for w in panel.findChildren(QComboBox)
                      if visible(w) and w.findText(product, Qt.MatchFlag.MatchContains) >= 0), None)
        if button:
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        elif combo:
            target = combo.findText(product, Qt.MatchFlag.MatchContains)
            QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
            QTest.keyClick(combo.view(), Qt.Key.Key_Home)
            for _ in range(target):
                QTest.keyClick(combo.view(), Qt.Key.Key_Down)
            QTest.keyClick(combo.view(), Qt.Key.Key_Return)
        else:
            return False
        return True

    def capture_turn(self, *, context):
        final = context.snapshot.messages[-1]
        text = final.text or ""
        program = self.program if self.program and final.kind == "assistant" else None
        prose = program.prose if program else text
        checks = []
        if self.interactive and not context.turns:
            checks.append(OutcomeCheck("initial_margin", 1845 in amounts(prose), "1845"))
            checks.append(OutcomeCheck("interactive_suffix", bool(program and program.source), "complete answer"))
            if not self.desktop_checks and program and program.source:
                status = first_render(program)
                checks.append(OutcomeCheck("initial_render_tree", status == "ready", status))
        else:
            expected = 1642 if context.turns else 1845
            checks.append(OutcomeCheck("direct_amount", amounts(prose) == [expected] and "元" in prose, str(expected)))
            checks.append(OutcomeCheck("no_unrequested_controls", program is None, "direct answer"))
            if self.edited_request:
                sent = next(m for m in reversed(context.snapshot.messages) if m.kind == "user")
                content = [b.text for b in blocks_from_payload(sent.content_payload) if isinstance(b, TextBlock)]
                checks.append(OutcomeCheck("confirmed_submission", content == [self.edited_request], "edited draft"))
        checks.extend(self.desktop_checks)
        observation = Observation(prose, tuple(checks), tuple(self.observed))
        self.desktop_checks.clear()
        self.observed.clear()
        return observation

    def assess(self, *, context):
        per_turn = tuple(t.evidence.checks for t in context.turns)
        return BenchmarkCaseAssessment(
            semantic_checks=(
                *(c for checks in per_turn for c in checks),
                OutcomeCheck("all_turns_delivered", len(per_turn) == self.turn_count, str(len(per_turn))),
            ),
            integrity_checks=(OutcomeCheck("interaction_observable", not self.unobserved, "driver coverage"),),
            turn_checks=per_turn,
        )


class QuoteTask(AnswerTask):
    """Keep the full business fixture and oracle independent from the model's computations."""

    def __init__(self):
        super().__init__(True)
        self.case_id = "answer.restock.v1.quotes"
        self.business = RestockDecisionTask()

    def validate_input(self):
        super().validate_input()
        return sha256_text(self.business.validate_input() + QUOTES + EDIT)

    def build_submissions(self, *, thread_id, fq_model_key):
        first, = self.business.build_submissions(thread_id=thread_id, fq_model_key=fq_model_key)
        notes = (self.business.folder / "business_notes.txt").read_text(encoding="utf-8")
        return (
            first.model_copy(update={"text": QUOTES + "\n\n" + notes}),
            SubmitUserTurnInput(thread_id=thread_id, fq_model_key=fq_model_key, text="每日坚果缺货。" + EDIT),
        )

    def capture_source_state(self, *, snapshot, services):
        self.business.capture_source_state(snapshot=snapshot, services=services)

    def capture_turn(self, *, context):
        delivery = self.business.capture_turn(context=context)
        observed = super().capture_turn(context=context)
        unchanged = OutcomeCheck("source_unchanged", delivery.sources_unchanged, "quotes")
        return Observation(observed.text, (*observed.checks, unchanged), observed.observed)

    def verify_choice(self, key, product, profit, primary, tables):
        offers = self.business.offers()
        candidates = []
        for table in tables:
            # A single display cell may include both the product name and its quotation ID.
            normalized = table.with_columns(
                pl.when(pl.col(c).str.count_matches(r"\bQ\d+\b") == 1)
                .then(pl.col(c).str.extract(r"\bQ\d+\b", 0)).otherwise(pl.col(c)).alias(c)
                for c in table.columns
            )
            candidates.extend(plan_projections(normalized, offers, self.business.oracle()))
        if not candidates:
            self.unobserved = True
        cost = primary.value("进价|采购成本|总成本|采购金额")
        boxes = primary.value("箱数|总箱")
        if not cost or not boxes:
            self.unobserved = True
        valid = len(tables) == 1 and any(
            not p.violations and not p.extra_rows and p.margin_cents == profit * 100
            and amounts(boxes or "") == [p.boxes] and amounts(cost or "") == [p.cost_cents / 100]
            and not any(q and offers[i]["product"] == product for i, q in p.quantities.items())
            for p in candidates
        )
        self.desktop_checks.append(OutcomeCheck(f"{key}_purchase_plan", valid, str(primary)[:400]))


def test_direct_answer(agent_harness_benchmark):
    agent_harness_benchmark.run(AnswerTask(False))


def test_interactive_restock(agent_harness_benchmark):
    agent_harness_benchmark.run(AnswerTask(True))


def test_interactive_quotes(agent_harness_benchmark):
    agent_harness_benchmark.run(QuoteTask())


SCENARIOS = {
    "budget": (
        "门店只能买一套。小套成本 2000 元、毛利 620 元，大套成本 2250 元、毛利 710 元。"
        "请先用一句话说预算 2240 元时的最高毛利。让我用滑块把预算从 2000 调到 2500，"
        "每次 10 元，初始 2240 元。只显示当前预算下最佳套装和最高毛利。"
    ),
    "month": (
        "核对六月净回款。东区原 40750 元，R07 退款由 7000 更正至 9000，R10 补登退款 9000。"
        "南区原 -1200 元，R12 退款由 1200 更正至 900。西区 32900 元，未变。"
        "先告诉我东区更正后净回款。请给我一张可以点击行的表，列出各区原值、更正后和变化。"
        "表下只解释当前选中区域的更正，注明退款编号和带方向的差额，默认选东区。"
    ),
    "rule": (
        "六月南区没有实收，有一笔五月订单在六月退款 1200 元。汇总六月净回款之前，"
        "先让我在回答里点选按退款发生月或只看本月订单，别替我预选。"
        "选择后只显示该口径下南区净回款，并能一键把选定口径带入输入框等待我的确认。"
    ),
    "invalid": (
        "某商品进价缺失，售价 42 元。帮我算毛利额并试算不同销量。不要猜测，不要假定成本为零。"
        "如果条件不足，只用一句话告诉我缺什么，不要试算。"
    ),
}


class ScenarioTask(AnswerTask):
    """Short single-turn probes with independently computable transitions and no fixture JSX."""

    def __init__(self, scenario):
        super().__init__(scenario != "invalid")
        self.turn_count = 1
        self.scenario = scenario
        self.case_id = f"answer.{scenario}.v1"
        self.prompt = SCENARIOS[scenario] + "请全程使用中文。"

    def validate_input(self):
        super().validate_input()
        return sha256_text(self.prompt)

    def build_submissions(self, *, thread_id, fq_model_key):
        return (SubmitUserTurnInput(thread_id=thread_id, fq_model_key=fq_model_key, text=self.prompt),)

    def capture_turn(self, *, context):
        prose = self.program.prose if self.program else context.snapshot.messages[-1].text or ""
        checks = list(self.desktop_checks)
        if self.interactive:
            source = self.program and self.program.source
            checks.append(OutcomeCheck("interactive_suffix", bool(source), "requested interaction"))
            if not self.desktop_checks and source:
                status = first_render(self.program)
                checks.append(OutcomeCheck("initial_render_tree", status == "ready", status))
            expected = {"budget": 620, "month": 29750}.get(self.scenario)
            if expected is not None:
                checks.append(OutcomeCheck("initial_amount", expected in amounts(prose), str(expected)))
        else:
            missing = re.search("进价|成本|采购价", prose) and re.search("缺|提供|需要|补充|未给|告知|没有|无法", prose)
            checks.append(OutcomeCheck("asks_for_cost", bool(missing) and set(amounts(prose)) <= {42}, prose[:180]))
            checks.append(OutcomeCheck("no_unfounded_simulation", self.program is None, "insufficient inputs"))
        return Observation(prose, tuple(checks), tuple(self.observed))

    def observe_desktop(self, view, bubble, wait):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QAbstractButton, QLabel, QPushButton, QScrollArea, QSlider, QTextBrowser, QToolButton

        from xenix.ui.conversation.answer_panel import AnswerPanel
        from xenix.ui.conversation.answer_widgets import AnswerTable

        def check(name, ok, detail):
            self.desktop_checks.append(OutcomeCheck(name, bool(ok), str(detail)[:340]))

        def missing(action):
            self.unobserved = True
            self.observed.append("unobserved: " + action)

        scroll = view.timeline.findChild(QScrollArea)

        def visible(w):
            if w.isVisible() and w.visibleRegion().isEmpty():
                scroll.ensureWidgetVisible(w, 10, 10)
                QTest.qWait(30)
            return w.isVisible() and not w.visibleRegion().isEmpty()

        browser = bubble.findChild(QTextBrowser)
        prose = browser.toPlainText() if browser else ""
        check("readable_prose", browser and visible(browser) and prose and "xenix-ui" not in prose, prose)
        self.observed.append(f"prose_chars={len(prose)}")
        panel = bubble.findChild(AnswerPanel)
        if not self.interactive:
            check("no_unrequested_controls", panel is None, "desktop")
            return
        if panel is None:
            check("interactive_panel", False, "missing")
            return

        def settle(action):
            start = perf_counter()
            wait(lambda: panel.status not in {"loading", "updating"}, timeout=10, error_code="interaction_timeout")
            self.observed.append(f"{action}_wait_ms={round((perf_counter() - start)*1000)}")
            QTest.qWait(50)
            check(action, panel.status == "ready" and visible(panel), panel.status)
            return panel.status == "ready"

        def current():
            if self.scenario == "month":
                for toggle in panel.findChildren(QToolButton):
                    if toggle.accessibleIdentifier() == "chat.answer.disclosure" and visible(toggle) and not toggle.isChecked():
                        QTest.mouseClick(toggle, Qt.MouseButton.LeftButton)
                        QTest.qWait(50)
                        self.observed.append("open_evidence=" + toggle.accessibleName())
            labels = [w.text() for w in panel.findChildren(QLabel) if visible(w)]
            rendered = " ".join(labels)
            self.observed.append(rendered)
            return rendered

        if not settle("post_snapshot"):
            return
        if self.scenario == "budget":
            for step, (budget, choice, margin) in enumerate(((2240, "小", 620), (2250, "大", 710), (2240, "小", 620))):
                slider = next((w for w in panel.findChildren(QSlider) if visible(w)), None)
                if slider is None:
                    return missing("budget slider")
                text = current()
                amount = readings(panel, visible).margin()
                check(f"budget_{step}", amounts(slider.accessibleDescription()) == [budget], slider.accessibleDescription())
                check(f"best_{step}", choice in text and ("小" if choice == "大" else "大") not in text
                      and (amounts(amount) == [margin] if amount else [n for n in amounts(text) if n in (620, 710)] == [margin]),
                      text)
                if step < 2:
                    QTest.keyClick(slider, Qt.Key.Key_Right if step == 0 else Qt.Key.Key_Left)
                    if not settle(f"move_{step}"):
                        return
            self.observed.append("budget_key_presses=2")
        elif self.scenario == "month":
            initial = current()
            east_decreased = readings(panel, visible).net_change() == -11000
            check("east_evidence", "R07" in initial and "R10" in initial and "R12" not in initial
                  and east_decreased, initial)
            table = next((w for w in panel.findChildren(AnswerTable) if visible(w)), None)
            if table is None:
                return missing("monthly table")
            rows = [[table.item(i, j).text() for j in range(table.columnCount())] for i in range(table.data_rows)]
            self.observed.append(str(rows))
            for region, expected in (("东区", [40750, 29750, -11000]), ("南区", [-1200, -900, 300]), ("西区", [32900, 32900, 0])):
                row = next((r for r in rows if region in r), [])
                check(f"row_{region}", sorted(amounts(" ".join(row))) == sorted(expected), row)
            target = next((i for i, row in enumerate(rows) if "南区" in row), None)
            if target is None:
                return missing("south region")
            cell = table.item(target, 0)
            table.scrollToItem(cell)
            QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=table.visualItemRect(cell).center())
            if settle("select_south"):
                south = current()
                south_increased = readings(panel, visible).net_change() == 300
                check("south_evidence", "R12" in south and "R07" not in south and "R10" not in south
                      and south_increased, south)
            self.observed.append("table_clicks=1")
        else:
            options = [w for w in panel.findChildren(QAbstractButton) if visible(w)
                       and w.accessibleIdentifier() in {"chat.answer.choice", "chat.answer.option"}]
            if not options:
                return missing("rule choices")
            check("no_preselection", not any(w.isChecked() for w in options), [w.text() for w in options])
            for key, rule, net in (("refund", "发生", -1200), ("order", "本月", 0)):
                if not self._select_product(panel, visible, rule):
                    return missing(rule)
                if not settle(f"select_{key}"):
                    return
                text = current()
                check(f"net_{key}", net in amounts(text) and (net != 0 or -1200 not in amounts(text)), text)
            draft = next((w for w in panel.findChildren(QPushButton) if visible(w)
                          and w.accessibleIdentifier() == "chat.answer.draft"), None)
            if draft is None:
                return missing("draft")
            QTest.mouseClick(draft, Qt.MouseButton.LeftButton)
            actual = view.composer.editor.toPlainText()
            check("order_draft", "本月" in actual and "订单" in actual and "发生月" not in actual, actual)
            self.observed.extend([actual, "rule_selections=2, draft_clicks=1"])


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_answer_scenarios(agent_harness_benchmark, scenario):
    agent_harness_benchmark.run(ScenarioTask(scenario))
