"""Connected desktop checks use an offline transport and real guest isolation."""

from __future__ import annotations

from pathlib import Path
import re

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QLabel, QLineEdit, QListWidget, QPushButton, QRadioButton, QSlider, QTextBrowser, QToolButton,
    QWidget,
)
import pytest
from sqlmodel import select

from tests.support.ui_queries import find_control, find_controls
from tests.ui.test_settings_dialog import _build_dialog
from tests.ui.test_connected_conversation_acceptance import _build_connected_window, _model_switch_settings
from xenix.services import answer_ui
from xenix.services.agent.chat_projection import ChatProjection
from xenix.services.agent.chatbot_events import ChatbotEvent
from xenix.services.llm import FrozenLLMSettingsSource, LLMService, OpenAICompatibleChatProvider
from xenix.services.llm.messages import blocks_from_payload
from xenix.services.llm.providers import ProviderMessage, ProviderResponse, ProviderStreamEvent
from xenix.services.storage.models import ConversationMessageKind, ConversationMessageRow
from xenix.ui.conversation.answer_panel import AnswerPanel
from xenix.ui.conversation.answer_runtime import AnswerWorker, validated_document, validated_tree
from xenix.ui.conversation.answer_widgets import AnswerTable, TrendPlot
from xenix.ui.conversation.timeline import ChatTimeline


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    import sys

    if sys.platform != "win32":
        pytest.skip("Windows desktop runtime")
    monkeypatch.setenv("XENIX_APP_HOME", str(tmp_path))
    monkeypatch.delenv("XENIX_GENERATIVE_UI", raising=False)
    assert answer_ui.enabled(), "pdm run prepare must install the locked Windows answer runtime"


def test_only_designated_answer_suffix_is_interpreted():
    ordinary = "Example\n~~~md\n~~~xenix-ui\ntext\n~~~\n~~~"
    assert answer_ui.split_answer(ordinary) is None
    typo = "Result\n~~~xeniox-ui\nfunction Answer(){return <Text>secret</Text>}\n~~~\nMore"
    assert answer_ui.split_answer(typo, allow_postscript=True) == answer_ui.InteractiveAnswer("Result\n\nMore", "")
    assert answer_ui.visible_text(typo, answer_ui.RICH_MARKER) == "Result\n\nMore"
    text = "Example\n~~~xenix-ui\nfunction Answer(){}\n~~~"
    assert answer_ui.visible_text(text, "Legacy prompt") == text
    assert answer_ui.visible_text(text, answer_ui.RICH_MARKER) == "Example"
    assert not answer_ui.split_answer(text + "\nTrailing paragraph").source
    with_note = text + "\nTrailing paragraph"
    assert answer_ui.visible_text(with_note, answer_ui.MARKER) == "Example\n\nTrailing paragraph"
    assert answer_ui.visible_text(with_note, answer_ui.RICH_MARKER) == "Example\n\nTrailing paragraph"
    assert answer_ui.split_answer(with_note, allow_postscript=True).source == "function Answer(){}"
    assert not answer_ui.split_answer(with_note + "\n" + text, allow_postscript=True).source
    assert answer_ui.split_answer("Plain\n~~~jsx\nconst a=1\n~~~") is None
    assert answer_ui.split_answer("Visible\n~~~xenix-ui\nunfinished").source == ""
    assert answer_ui.split_answer("Visible\n~~~xenix-ui data=15\nfunction Answer(){}\n~~~").dataset_id == 15
    assert answer_ui.split_answer("~~~xenix-ui\nfunction Answer(){}\n~~~").source == ""


@pytest.mark.parametrize("payload", [
    '{"kind":"metric","label":"x","value":"name","baseline":5}',
    '{"kind":"bar","label":"x","value":12,"max":10}',
    '{"kind":"slider","min":1,"max":4,"value":2,"step":3,"action":1,"label":"x"}',
    '{"kind":"choice","options":["a","b"],"hints":["one"],"label":"x","action":1}',
    '{"kind":"trend","label":"x","points":[[2,1],[2,2]]}',
    '{"kind":"trend","label":"x","points":[[1,1],[2,2]],"cursor":5}',
    '{"kind":"table","columns":["a","b"],"rows":[["1",0]],"totals":[0]}',
    '{"kind":"table","columns":["a","b"],"rows":[["1","2"]],"barColumn":1}',
    '{"kind":"table","columns":["id"],"rows":[["id"]],"highlight":1}',
    '{"kind":"disclosure","label":"x","children":[' * 9 + '{"kind":"text","text":"ok"}' + ']}' * 9,
    '{"kind":"html","text":"<a>open</a>"}',
    '{"kind":"button","label":"Open","action":-1}',
    '{"kind":"draft","text":"Hi","send":true}',
    '{"kind":"table","columns":["A"],"rows":[["a","b"]]}',
    '{"kind":"slider","min":1,"max":4,"value":7,"action":1,"label":"x"}',
    '{"kind":"stack","children":[' * 10 + '{"kind":"text","text":"ok"}' + ']}' * 10,
])
def test_invalid_display_is_rejected(payload):
    with pytest.raises(ValueError):
        validated_tree(payload)


@pytest.mark.parametrize(("source", "status"), [
    ("function Answer(){ return <Text>;", "compile"),
    ("function Answer(){ while(true) {} }", "timeout"),
    ("function Answer(){return <Text>{'x'.repeat(20000000)}</Text>}", "runtime"),
    ("function Answer(){ return <Text>{process.env.SECRET}</Text> }", "runtime"),
    ("function Answer(){ return <Text>{require('fs')}</Text> }", "runtime"),
    ("function Answer(){ return <Text>{fetch('invalid')}</Text> }", "runtime"),
    ("function Answer(){ return <Text>{'x'.repeat(35000)}</Text> }", "oversize"),
])
def test_worker_failure_is_bounded(qtbot, runtime, source, status):
    worker = AnswerWorker(None, answer_ui.InteractiveAnswer("Readable", source))
    with qtbot.waitSignal(worker.failed, timeout=11000) as failure:
        worker.start()
    assert failure.args == [status]


def test_model_example_runs_in_product_worker(qtbot, runtime):
    example = answer_ui.INSTRUCTIONS.split("Example document:", 1)[1].split("Scripts use standard", 1)[0]
    worker = AnswerWorker(None, answer_ui.split_document(example))
    with qtbot.waitSignal(worker.rendered, timeout=10000) as rendered:
        worker.start()
    first = rendered.args[0]
    assert [child.kind for child in first.children] == [
        "markdown", "row", "row", "bar", "markdown", "disclosure", "replies",
    ]
    with qtbot.waitSignal(worker.rendered, timeout=3000) as changed:
        worker.activate(first.children[1].children[1].action, None)
    metric = changed.args[0].children[2].children[1]
    assert (metric.value, metric.baseline) == (28, 20)
    table = changed.args[0].children[5].children[0]
    assert (table.rows, table.totals, table.barColumn) == ([["A", 3, 24], ["B", 1, 4]], [1, 2], 2)
    replies = changed.args[0].children[6]
    assert [reply.attach for reply in replies.children] == [False, True]
    worker.stop()


def test_document_keeps_markdown_scripts_and_components_in_order():
    answer = answer_ui.split_document(
        'Intro.\n\n<script>\nconst a = 1;\n</script>\n\n<Metric label="A" value={a}/>\n\nAfter.'
    )
    assert answer.parts == (
        ("markdown", "Intro."), ("script", "\nconst a = 1;\n"),
        ("jsx", '<Metric label="A" value={a}/>'), ("markdown", "After."),
    )
    assert answer.document and answer.source and answer.prose == "Intro.\n\nAfter."


def test_document_leaves_code_and_comparisons_as_markdown():
    prose = "```jsx\n<Metric/>\n```\n\n~~~\n<script>\n~~~\n\nUse `<Text>` when a < b."
    answer = answer_ui.split_document(prose + "\n\n<Text>ok</Text>")
    assert answer.parts == (("markdown", prose), ("jsx", "<Text>ok</Text>"))
    assert answer_ui.split_document(prose) is None
    assert answer_ui.split_document("# Title\n\n<b>bold</b> and a < b.") is None


@pytest.mark.parametrize("component", [
    """<Text>{"}" + `a } ${x ? "{" : "}"} b`}</Text>""",
    "<Row>\n  {rows.map(r => <Text>{r.a}</Text>)}\n\n  {a<b ? 1 : 2}\n</Row>",
])
def test_document_component_ends_after_nested_braces(component):
    answer = answer_ui.split_document(component + "\n\nAfter.")
    assert answer.parts == (("jsx", component), ("markdown", "After."))


def test_document_contains_unclosed_elements():
    answer = answer_ui.split_document("<Row>\n<Text>a</Text>\n\nLater paragraph.\n\n<Text>ok</Text>")
    assert answer.parts == (
        ("broken", "<Row>\n<Text>a</Text>"), ("markdown", "Later paragraph."), ("jsx", "<Text>ok</Text>"),
    )
    script = answer_ui.split_document("Before.\n\n<script>\nconst a = 1;")
    assert [kind for kind, _ in script.parts] == ["markdown", "broken"]
    assert script.prose == "Before." and not script.source


def test_document_binding_prose_and_progress():
    text = 'One.\n\n<script data="77">\n</script>\n<Text>{rows.length}</Text>\nTwo.'
    assert answer_ui.split_document(text).dataset_id == 77
    assert answer_ui.visible_text(text, answer_ui.DOCUMENT_MARKER) == "One.\n\nTwo."
    assert answer_ui.answer_started("Intro\n<Metric value={1}/>", answer_ui.DOCUMENT_MARKER)
    assert answer_ui.answer_started("Intro\n<script>", answer_ui.DOCUMENT_MARKER)
    assert not answer_ui.answer_started("Intro <Metric/>\n<b>bold</b>", answer_ui.DOCUMENT_MARKER)


def test_invalid_document_part_breaks_only_itself():
    document = validated_document(
        '{"kind":"document","children":[{"kind":"text","text":"ok"},'
        '{"kind":"bar","label":"x","value":12,"max":10},{"kind":"markdown","text":"after"}]}'
    )
    assert [child.kind for child in document.children] == ["text", "broken", "markdown"]


def test_failing_components_leave_the_rest_of_the_document(qtbot, runtime):
    answer = answer_ui.split_document(
        'Summary.\n\n<Metric label="Good" value={5}/>\n\n'
        '<Metric label="Throws" value={missing.x}/>\n\n<Metric label="Syntax" value={1 +}/>'
    )
    worker = AnswerWorker(None, answer)
    with qtbot.waitSignal(worker.rendered, timeout=10000) as rendered:
        worker.start()
    assert [child.kind for child in rendered.args[0].children] == ["markdown", "metric", "broken", "broken"]
    worker.stop()


def test_document_panel_goes_live_and_follows_the_selection(qtbot, runtime):
    text = (Path(__file__).parent / "fixtures" / "answers" / "document.md").read_text(encoding="utf-8")
    answer = answer_ui.split_document(text + "\n<Text>{missing.x}</Text>\n")
    panel = AnswerPanel(answer, None, markdown=QLabel)
    qtbot.addWidget(panel)
    panel.show()
    with qtbot.waitSignal(panel.live_changed, timeout=10000) as live:
        panel.start()
    assert live.args == [True]
    assert find_control(panel, "chat.answer.markdown", QLabel).text().startswith("麻婆豆腐")
    assert find_control(panel, "chat.answer.broken", QLabel).text()
    assert _table(panel).item(0, 1).text() == "12"
    buttons = find_controls(panel, "chat.answer.reply", QPushButton)
    assert [b.accessibleName() for b in buttons] == ["做成套餐", "用我自己的点单数据再算一遍"]
    with qtbot.assertNotEmitted(panel.live_changed):
        qtbot.keyClick(find_control(panel, "chat.answer.select", QComboBox), Qt.Key.Key_Down)
        qtbot.waitUntil(lambda: panel.status == "ready" and "当前主菜是回锅肉，卖出 7 份。" in _visible_text(panel))
    with qtbot.waitSignal(panel.live_changed) as live:
        panel.stop()
    assert live.args == [False]


def test_decimal_totals_keep_plain_identifiers_and_skip_footer_activation(qtbot):
    tree = validated_tree(
        '{"kind":"table","columns":["ID","Total"],"rows":[["000123",0.1],["000456",0.2]],'
        '"totals":[1],"barColumn":1,"action":0}'
    )
    table = AnswerTable(tree)
    qtbot.addWidget(table)
    table.show()
    assert table.item(0, 0).text() == "000123"
    assert table.item(2, 1).text() == "0.3"
    chosen = []
    table.row_activated.connect(chosen.append)
    for row in (0, 2):
        qtbot.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=table.visualItemRect(table.item(row, 1)).center())
    assert chosen == [0]


def test_binding_never_reads_another_turns_data(runtime, monkeypatch):
    class Datasets:
        def preview_dataset(self, dataset_id):
            pytest.fail("unattached data cannot be read")

    projection = ChatProjection(None, Datasets())
    request = ChatbotEvent(id="1", kind="text", author="user",
                           content_blocks=[{"type": "dataset", "dataset_id": 15, "row_count": 2}])
    next_request = ChatbotEvent(id="2", kind="text", author="user")
    reply = ChatbotEvent(id="3", kind="text", author="assistant",
                         text="Read me\n~~~xenix-ui data=15\nfunction Answer(){}\n~~~")
    projection._project_answers([request, next_request, reply], fresh_answer=True)
    assert reply.interactive_answer.prose == "Read me"
    assert not reply.interactive_answer.source
    monkeypatch.setenv("XENIX_GENERATIVE_UI", "0")
    projection._project_answers([request, reply], fresh_answer=True)
    assert not reply.interactive_answer.source and not reply.interactive_answer.auto_start


def test_interrupted_callback_releases_guest(qtbot, runtime):
    source = "function Answer(){return <Button onClick={()=>{while(true){}}}>Try</Button>}"
    worker = AnswerWorker(None, answer_ui.InteractiveAnswer("Readable", source))
    with qtbot.waitSignal(worker.rendered, timeout=11000) as reply:
        worker.start()
    with qtbot.waitSignal(worker.failed, timeout=3000) as failure:
        worker.activate(reply.args[0].action, None)
    assert failure.args == ["timeout"]
    assert worker._job is None


def test_desktop_answer_survives_snapshot_and_reopens_inert(qtbot, runtime, storage, tmp_path, monkeypatch):
    responses = []
    initial = """Two lots cost 160.
~~~xenix-ui data=ID
function Answer() {
  const [count, set] = useState(2);
  return <Stack>
    <Button onClick={() => set(3)}>Three</Button>
    <Text>{count * rows[0].price} yuan</Text>
    <Draft text={"Buy " + count + " lots."}/>
  </Stack>;
}
~~~"""

    def respond(self, payload):
        nonlocal initial
        responses.append(payload["messages"])
        if len(responses) == 1:
            dataset_id = re.search(r"dataset_id: (\d+)", responses[0][-1]["content"])[1]
            initial = initial.replace("data=ID", f"data={dataset_id}")
        content = initial if len(responses) == 1 else "Three lots cost 240."
        return {"choices": [{"message": {"role": "assistant", "content": content}}]}

    monkeypatch.setattr(OpenAICompatibleChatProvider, "_post_json", respond)
    # A thread created before answer documents keeps its v1 prompt.
    monkeypatch.setattr(answer_ui, "INSTRUCTIONS", "\n" + answer_ui.RICH_MARKER)
    llm = LLMService(FrozenLLMSettingsSource(_model_switch_settings()))
    window = _build_connected_window(qtbot, storage=storage, tmp_path=tmp_path, llm_service=llm)
    find_control(window, "main.history.new-thread", QPushButton).click()
    view = window._thread_detail_view
    file = tmp_path / "prices.csv"
    file.write_text("price\n80\n", encoding="utf-8")
    view.composer.add_local_files([str(file)])
    view.composer.editor.setPlainText("Compare costs.")
    qtbot.mouseClick(view.composer.send_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: bool(responses) and window.conversation_idle, timeout=15000)
    panel = view.findChild(AnswerPanel)
    assert panel is not None
    qtbot.waitUntil(lambda: panel.status != "loading", timeout=10000)
    assert panel.status == "ready", (responses[0][-1], panel.answer)
    assert any("160 yuan" == w.text() for w in panel.findChildren(QLabel))
    qtbot.mouseClick(find_control(panel, "chat.answer.choice", QPushButton), Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: panel.status == "ready")
    window._chat_workspace.open_thread(window.conversation_thread_id)
    qtbot.waitUntil(lambda: any(w.isVisible() and "240 yuan" == w.text() for w in panel.findChildren(QLabel)))
    view.composer.editor.setPlainText("Existing draft.")
    qtbot.mouseClick(_draft_button(panel), Qt.MouseButton.LeftButton)
    assert view.composer.editor.toPlainText() == "Existing draft.\nBuy 3 lots."
    assert len(responses) == 1
    view.composer.editor.appendPlainText("Confirm.")
    qtbot.mouseClick(view.composer.send_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: len(responses) == 2 and window.conversation_idle, timeout=15000)
    assert answer_ui.MARKER in responses[0][0]["content"]
    history = next(message for message in responses[1] if message["role"] == "assistant")
    assert history["content"] == "Two lots cost 160."
    with storage.session_factory() as session:
        messages = session.exec(select(ConversationMessageRow).order_by(ConversationMessageRow.id)).all()
        assert [m.text for m in messages if m.kind == ConversationMessageKind.ASSISTANT] == [
            initial, "Three lots cost 240.",
        ]
        assert blocks_from_payload(messages[-2].content_payload)[0].text == "Existing draft.\nBuy 3 lots.\nConfirm."
    monkeypatch.setenv("XENIX_GENERATIVE_UI", "0")
    window._chat_workspace.refresh_interactive_answers()
    assert panel.worker is None
    view.composer.editor.setPlainText("Explain again.")
    qtbot.mouseClick(view.composer.send_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: len(responses) == 3 and window.conversation_idle, timeout=15000)
    assert answer_ui.MARKER not in responses[2][0]["content"]
    assert all("xenix-ui" not in m["content"] for m in responses[2])
    assert not any(p.isVisible() for p in view.findChildren(AnswerPanel))
    monkeypatch.delenv("XENIX_GENERATIVE_UI")
    window.close()
    assert panel.worker is None

    reopened = _build_connected_window(qtbot, storage=storage, tmp_path=tmp_path, llm_service=llm)
    recent = find_control(reopened, "main.history.thread-list", QListWidget)
    qtbot.mouseClick(recent.viewport(), Qt.MouseButton.LeftButton, pos=recent.visualItemRect(next(recent.item(row) for row in range(recent.count()) if isinstance(recent.item(row).data(Qt.ItemDataRole.UserRole), int))).center())
    old = reopened.findChild(AnswerPanel)
    assert old.status == "idle" and old.worker is None
    prose = " ".join(w.toPlainText() for w in reopened.findChildren(QTextBrowser))
    assert "160" in prose and "240" in prose and "function Answer" not in prose
    qtbot.mouseClick(find_control(old, "chat.answer.open", QPushButton), Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: old.status == "ready", timeout=10000)
    assert len(responses) == 3
    reopened.close()


@pytest.fixture
def reply(qtbot, runtime):
    panels = []

    def load(name):
        source = (Path(__file__).parent / "fixtures" / "answers" / f"{name}.jsx").read_text(encoding="utf-8")
        panel = AnswerPanel(answer_ui.InteractiveAnswer("Prose", source), None)
        panels.append(panel)
        qtbot.addWidget(panel)
        panel.resize(776, 640)
        panel.show()
        panel.start()
        qtbot.waitUntil(lambda: panel.status != "loading", timeout=10000)
        assert panel.status == "ready"
        return panel

    yield load
    for panel in panels:
        panel.stop()


def _visible_text(panel):
    return " ".join(w.text() for w in panel.findChildren(QLabel) if w.isVisible())


def _click(qtbot, panel, text):
    button = next(w for w in panel.findChildren(QPushButton) if w.isVisible() and w.accessibleName() == text)
    qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: panel.status == "ready")


def _draft_button(panel: AnswerPanel) -> QPushButton:
    # The previous render tree is hidden until Qt processes deleteLater().
    visible = [w for w in find_controls(panel, "chat.answer.draft", QPushButton) if w.isVisible()]
    assert len(visible) == 1
    return visible[0]


def _table(panel):
    return next(w for w in panel.findChildren(AnswerTable) if w.isVisible())


def test_plan_uses_numeric_columns_and_compares_changes_in_narrow_and_wide_views(qtbot, reply):
    panel = reply("stock")
    table = _table(panel)
    assert table.item(0, 0).text() == "气泡水  Q101"
    assert table.item(0, 3).text() == "1,560"
    assert table.item(0, 3).textAlignment() & Qt.AlignmentFlag.AlignRight
    assert table.item(4, 4).text() == "1,690"
    assert table.item(4, 4).font().bold()
    assert "155" in _visible_text(panel)
    qtbot.waitUntil(lambda: table.horizontalScrollBar().maximum() == 0)
    panel.resize(380, 700)
    qtbot.waitUntil(lambda: table.width() <= 380)
    table.scrollToItem(table.item(4, 4))
    qtbot.waitUntil(lambda: table.viewport().rect().contains(table.visualItemRect(table.item(4, 4))))
    panel.resize(776, 640)
    qtbot.waitUntil(lambda: table.horizontalScrollBar().maximum() == 0)
    _click(qtbot, panel, "对比原方案")
    assert _table(panel).item(5, 3).text() == "-155"
    assert "955" in _visible_text(panel) and "800" in _visible_text(panel)
    _click(qtbot, panel, "全部有货")
    assert "采购组合没有变化" in _visible_text(panel)
    assert not any(w.isVisible() for w in panel.findChildren(AnswerTable))


def test_bundle_keeps_expanded_comparisons_local_across_scenario_switches(qtbot, reply):
    panel = reply("bundle")
    assert "丙套" in _visible_text(panel) and "1,690 元" in _visible_text(panel)
    assert not panel.findChild(AnswerTable).isVisible()
    qtbot.mouseClick(panel.findChild(QToolButton), Qt.MouseButton.LeftButton)
    assert _table(panel).item(2, 4).text() == "推荐"
    _click(qtbot, panel, "无糖茶缺货")
    assert "乙套" in _visible_text(panel) and "1,845 元" in _visible_text(panel)
    assert _table(panel).item(1, 4).text() == "推荐"
    with qtbot.waitSignal(panel.draft_requested) as captured:
        _draft_button(panel).click()
    assert captured.args[0].startswith("无糖茶缺货")


def test_budget_tracks_slider_steps_and_quick_choices(qtbot, reply):
    panel = reply("budget")
    assert "1,415 元" in _visible_text(panel)
    slider = panel.findChild(QSlider)
    qtbot.keyClick(slider, Qt.Key.Key_Right)
    qtbot.waitUntil(lambda: panel.status == "ready" and "2,260 元" in _visible_text(panel))
    assert next(w for w in panel.findChildren(TrendPlot) if w.isVisible()).node.cursor == 2260
    _click(qtbot, panel, "最优解最低预算")
    assert "1,845 元" in _visible_text(panel)
    assert "2,920 元" in _visible_text(panel)
    assert _table(panel).data_rows == 4


def test_monthly_table_selects_evidence_by_click_and_keyboard(qtbot, reply):
    panel = reply("month")
    table = _table(panel)
    assert "R07" in _visible_text(panel) and "-11,000" in _visible_text(panel)
    qtbot.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=table.visualItemRect(table.item(3, 0)).center())
    qtbot.waitUntil(lambda: panel.status == "ready" and "R12" in _visible_text(panel))
    assert "+300 元" in _visible_text(panel)
    table = _table(panel)
    qtbot.keyClick(table, Qt.Key.Key_Up)
    qtbot.keyClick(table, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: panel.status == "ready" and "R19" in _visible_text(panel))
    _click(qtbot, panel, "只看金额变化")
    assert _table(panel).data_rows == 2
    assert "R07" in _visible_text(panel)


def test_custom_rule_stays_in_an_editable_draft(qtbot, reply):
    panel = reply("rule")
    assert panel.findChild(QLineEdit) is None
    assert not any(w.isVisible() and w.accessibleIdentifier() == "chat.answer.draft"
                   for w in panel.findChildren(QPushButton))
    options = panel.findChildren(QRadioButton)
    assert "旧订单" in options[0].accessibleDescription()
    qtbot.mouseClick(options[0], Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: panel.status == "ready" and "1,200 元" in _visible_text(panel))
    custom = next(w for w in panel.findChildren(QRadioButton) if w.isVisible() and w.text() == "自定义口径")
    qtbot.mouseClick(custom, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: panel.status == "ready" and panel.findChild(QLineEdit) is not None)
    action = _draft_button(panel)
    assert not action.isEnabled()
    entry = panel.findChild(QLineEdit)
    entry.setText("以银行入账日为准。")
    panel.changeEvent(QEvent(QEvent.Type.LanguageChange))
    assert next(w for w in panel.findChildren(QLineEdit) if w.isVisible()).text() == "以银行入账日为准。"
    with qtbot.waitSignal(panel.draft_requested) as captured:
        _draft_button(panel).click()
    assert captured.args == ["以银行入账日为准。\n请按这个口径汇总 6 月净回款，并标明排名。"]


def test_other_markdown_is_preserved_even_if_program_is_ambiguous():
    suffix = "[Download](artifact://12)\n\n~~~csv\nname,value\nA,1\n~~~"
    for header in ("xenix-ui", "xenix-ui data=no"):
        text = f"Conclusion\n~~~{header}\nsecret\n~~~\n{suffix}"
        answer = answer_ui.split_answer(text, allow_postscript=True)
        assert answer.prose == "Conclusion\n\n" + suffix
        assert bool(answer.source) == (header == "xenix-ui")
        duplicate = answer_ui.split_answer(text + "\n~~~xenix-ui\nprivate\n~~~\nMore", allow_postscript=True)
        assert not duplicate.source
        assert duplicate.prose == answer.prose + "\n\nMore"


def test_missing_explanation_offers_only_an_editable_draft(qtbot):
    panel = AnswerPanel(answer_ui.split_answer("~~~xenix-ui\nsecret\n~~~"), None)
    qtbot.addWidget(panel)
    panel.show()
    assert panel.worker is None
    with qtbot.waitSignal(panel.draft_requested) as text:
        find_control(panel, "chat.answer.open", QPushButton).click()
    assert text.args[0] and "secret" not in text.args[0]


def test_setting_defaults_on_and_persists_immediately(qapp, qtbot, runtime, monkeypatch, tmp_path):
    dialogs = []

    def checkbox():
        dialog = _build_dialog(qapp=qapp, monkeypatch=monkeypatch, tmp_path=tmp_path, index_service=None)
        qtbot.addWidget(dialog)
        dialogs.append(dialog)
        return find_control(dialog, "settings.general.interactive-answers", QCheckBox)

    first = checkbox()
    assert first.isChecked() and answer_ui.enabled()
    first.click()
    assert not answer_ui.enabled()
    second = checkbox()
    assert not second.isChecked()
    second.click()
    assert answer_ui.enabled() and checkbox().isChecked()


def test_history_projection_defers_all_attachment_reads_until_activation(runtime):
    import polars as pl

    reads = []

    class Datasets:
        def preview_dataset(self, dataset_id):
            reads.append(dataset_id)
            return pl.DataFrame({"price": [5]})

    projection = ChatProjection(None, Datasets())
    events = []
    for i in range(1, 101):
        events.extend([
            ChatbotEvent(id=str(2*i), kind="text", author="user",
                         content_blocks=[{"type": "dataset", "dataset_id": i, "row_count": 1}]),
            ChatbotEvent(id=str(2*i+1), kind="text", author="assistant",
                         text=f"Total\n~~~xenix-ui data={i}\nfunction Answer(){{}}\n~~~"),
        ])
    projection._project_answers(events, fresh_answer=False)
    assert reads == []
    assert not any(e.interactive_answer and e.interactive_answer.auto_start for e in events)
    assert events[7].interactive_answer.load_rows() == '[{"price":5}]'
    assert reads == [4]


def test_split_stream_previews_prose_before_commit_and_withdraws_on_retry(qtbot, runtime, monkeypatch):
    from xenix.services.llm.conversation import _forward_progress

    class Retry(Exception):
        retryable = True

    attempts = []

    def stream(self, messages, tools):
        attempts.append(True)
        if len(attempts) == 1:
            yield ProviderStreamEvent(delta_text="Result\n~~~xen")
            yield ProviderStreamEvent(delta_text="ix-ui\nfunction Answer(){")
            raise Retry()
        yield ProviderStreamEvent(delta_text="New text")
        yield ProviderStreamEvent(response=ProviderResponse())

    monkeypatch.setattr(OpenAICompatibleChatProvider, "stream", stream)
    settings = _model_switch_settings().model_copy(update={"retry_attempts": 2})
    llm = LLMService(FrozenLLMSettingsSource(settings))
    monkeypatch.setattr(llm, "_retry_backoff", lambda _: None)
    events = llm.stream(messages=[ProviderMessage(role="system", content=answer_ui.RICH_MARKER)], tools=[])
    live = _forward_progress(events, 42)
    projection = ChatProjection(None, None)
    timeline = ChatTimeline()
    qtbot.addWidget(timeline)
    timeline.show()

    def apply(item):
        for event in projection.live_event(item, thread_id=1, client_submission_id="turn"):
            timeline.apply_chatbot_event(event.chatbot_event)

    first = next(live)
    assert len(attempts) == 1 and first.kind == "text_preview" and first.text == "Result"
    apply(first)
    shown = lambda: timeline.findChild(QTextBrowser).toPlainText()  # noqa: E731
    assert "Result" in shown() and "xen" not in shown()
    progress = next(live)
    assert progress.kind == "answer_progress"
    apply(progress)
    # The preview keeps the prose on screen; the block being written never shows.
    assert "Result" in shown() and "function" not in shown()
    assert not timeline.findChildren(AnswerPanel)
    withdrawn = next(live)
    assert withdrawn.kind == "text_preview" and withdrawn.text == ""
    apply(withdrawn)
    assert "Result" not in shown()
    retry = next(live)
    assert retry.kind == "retry"
    apply(retry)
    rest = list(live)
    assert [item.kind for item in rest] == ["text_preview"] and rest[0].text == "New text"
    assert len(attempts) == 2


def test_stop_during_initial_compile_releases_process(qtbot, runtime):
    from PySide6.QtCore import QProcess

    worker = AnswerWorker(None, answer_ui.InteractiveAnswer("Readable", "function Answer(){while(true){}}"))
    worker.start()
    worker.stop()
    assert worker._job is None
    assert worker._process.state() == QProcess.ProcessState.NotRunning


def test_reply_sends_its_complete_message_once(qtbot, reply):
    panel = reply("next_steps")
    table = _table(panel)
    assert [[table.item(row, col).text() for col in range(2)] for row in (1, 2)] == [["米饭", "3"], ["Total", "15"]]
    buttons = [w for w in find_controls(panel, "chat.answer.reply", QPushButton) if w.isVisible()]
    assert [b.text() for b in buttons] == ["做成套餐", "用我自己的点单数据再算一遍"]
    assert buttons[0].toolTip() == "把麻婆豆腐和米饭做成套餐，算一下毛利。"
    with qtbot.waitSignal(panel.reply_requested) as sent:
        qtbot.mouseClick(buttons[1], Qt.MouseButton.LeftButton)
    assert sent.args == ["用我自己的点单数据再算一遍", True]
    # Picking files can still be cancelled, so the next steps stay open.
    assert all(b.isEnabled() for b in buttons)
    with qtbot.waitSignal(panel.reply_requested) as sent:
        qtbot.mouseClick(buttons[0], Qt.MouseButton.LeftButton)
    assert sent.args == ["把麻婆豆腐和米饭做成套餐，算一下毛利。", False]
    assert not any(b.isEnabled() for b in buttons)
    with qtbot.assertNotEmitted(panel.reply_requested):
        buttons[1].click()


def test_document_preview_renders_finished_parts_and_hands_over_on_commit(qtbot, runtime):
    from dataclasses import replace

    from xenix.services.agent.chatbot_events import build_activity_chatbot_event
    from xenix.ui.conversation.answer_stream import AnswerStream

    text = (
        "先看结论。\n\n<script>\nconst [n, setN] = useState(2)\n</script>\n\n"
        '<Metric\n  label="份数"\n  value={n}\n/>\n\n收尾一句。'
    )
    timeline = ChatTimeline()
    qtbot.addWidget(timeline)
    timeline.show()

    def preview(body):
        event = build_activity_chatbot_event(pending_message_id=9, sequence_index=0)
        event.summary = "answer_preview_document"
        event.text = body
        timeline.apply_chatbot_event(event)

    preview(text[: text.index("  value")])
    stream = timeline.findChild(AnswerStream)
    assert stream is not None
    qtbot.waitUntil(lambda: bool(find_controls(timeline, "chat.answer.pending", QWidget)))
    preview(text)
    qtbot.waitUntil(lambda: not [w for w in find_controls(stream, "chat.answer.pending", QWidget) if w.isVisible()])
    assert "收尾一句" in " ".join(b.toPlainText() for b in stream.findChildren(QTextBrowser))
    # Controls stay inert until the answer is committed.
    assert not stream.isEnabled() or all(not w.isEnabled() for w in stream.findChildren(QPushButton))

    user = ChatbotEvent(id="1", kind="text", author="user", text="算一下")
    reply = ChatbotEvent(id="2", kind="text", author="assistant", text=text)
    reply.interactive_answer = replace(answer_ui.split_document(text), auto_start=True)
    timeline.render_events([user, reply])
    panel = timeline._answers["2"]
    qtbot.waitUntil(lambda: timeline._handoff is None, timeout=6000)
    assert panel.isVisible()
    assert not [s for s in timeline.findChildren(AnswerStream) if s.isVisible()]
    timeline.stop_answers()


def test_rebuilt_timeline_moves_a_running_answer_without_losing_its_text(qtbot, runtime):
    """Choosing a reply sends a message, and the harness then rebuilds every message of the timeline."""
    from dataclasses import replace

    from shiboken6 import isValid

    text = (Path(__file__).parent / "fixtures" / "answers" / "document.md").read_text(encoding="utf-8")
    timeline = ChatTimeline()
    qtbot.addWidget(timeline)
    timeline.resize(760, 900)
    timeline.show()
    user = ChatbotEvent(id="1", kind="text", author="user", text="算一下")
    reply = ChatbotEvent(id="2", kind="text", author="assistant", text=text)
    reply.interactive_answer = replace(answer_ui.split_document(text), auto_start=True)
    timeline.render_events([user, reply])
    panel = timeline._answers["2"]
    qtbot.waitUntil(lambda: panel.live and panel.status == "ready", timeout=10000)
    first = timeline._event_widgets_by_id["2"]

    timeline.render_events([user, reply, ChatbotEvent(id="3", kind="text", author="user", text="做成套餐")])
    bubble = timeline._event_widgets_by_id["2"]
    qtbot.waitUntil(lambda: not isValid(first))
    assert bubble.isAncestorOf(panel) and bubble._browser.isHidden()
    views = [view for view in find_controls(panel, "chat.answer.markdown", QWidget) if view.isVisible()]
    assert views and all(view.height() > 1 for view in views)
    with qtbot.waitSignal(panel.live_changed):
        timeline.stop_answers()
    assert not bubble._browser.isHidden()


def test_pending_link_click_is_ignored_and_shimmers(qtbot):
    from types import SimpleNamespace

    from PySide6.QtCore import QUrl

    from xenix.ui.conversation.widgets import ChatMessageBubble

    opened = []
    from xenix.ui.conversation.presentation import ChatbotBlock

    bubble = ChatMessageBubble(
        author="assistant",
        blocks=[ChatbotBlock(type="markdown", text="测算明细见 [毛利空间测算](artifact://148)")],
        artifact_resolver=lambda uri: SimpleNamespace(ready_to_open=False),
    )
    qtbot.addWidget(bubble)
    bubble.link_activated.connect(opened.append)
    bubble.show()
    assert bubble._links is not None and bubble._links.active
    bubble._handle_link_activated(QUrl("xenix-pending:artifact://148"))
    assert opened == []


def test_comparison_reads_digits_written_as_text_as_their_number():
    metric = validated_tree('{"kind":"metric","label":"x","value":"1,234.5","baseline":1000}')
    assert (metric.value, metric.baseline) == (1234.5, 1000)
