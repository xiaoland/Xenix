"""The interpreter behind interactive answers: script behaviour, limits and isolation."""

from __future__ import annotations

import json
from time import perf_counter

import pytest

from xenix.services import answer_ui
from xenix.services.answer_script import AnswerProgram, ScriptFailure


def document(text: str, rows: str | None = None) -> AnswerProgram:
    answer = answer_ui.split_document(text)
    return AnswerProgram(source=answer.source, parts=answer.parts, rows=rows)


def evaluate(expression: str) -> str:
    source = "function Answer(){ return <Text>{String(" + expression + ")}</Text> }"
    return json.loads(AnswerProgram(source=source, parts=(), rows=None).render())["text"]


@pytest.mark.parametrize(("expression", "expected"), [
    ("0.1 + 0.2", "0.30000000000000004"),
    ("1 + '2'", "12"),
    ("'3' * '4'", "12"),
    ("1 / 0", "Infinity"),
    ("NaN === NaN", "false"),
    ("null ?? 'x'", "x"),
    ("0 || 'x'", "x"),
    ("undefined?.a", "undefined"),
    ("Math.round(-2.5)", "-2"),
    ("(1.005).toFixed(2)", "1.00"),
    ("(1234567.891).toLocaleString()", "1,234,567.891"),
    ("[10, 9, 1].sort().join()", "1,10,9"),
    ("[10, 9, 1].sort((a, b) => a - b).join()", "1,9,10"),
    ("[1, 2, 3].reduce((a, b) => a + b, 0)", "6"),
    ("(({a, ...rest}) => Object.keys(rest).join())({a: 1, b: 2, c: 3})", "b,c"),
    ("[...'ab', ...[1]].length", "3"),
    ("typeof missing", "undefined"),
    ("`${1 + 1} 份`", "2 份"),
    ("new Set([1, 1, 2]).size", "2"),
])
def test_expressions_follow_javascript(expression, expected):
    assert evaluate(expression) == expected


@pytest.mark.parametrize("body", [
    "while (true) {}",
    "const f = () => f(); f()",
    "let s = 'x'; for (;;) s += s",
    "const a = [1]; for (;;) a.push(...a)",
    "'x'.repeat(1e9)",
    "new Array(1e9).fill(0)",
    "'x'.padStart(1e9)",
    "let a = []; for (let i = 0; i < 1e9; i++) a = [a]",
])
def test_runaway_scripts_end_quickly(body):
    program = AnswerProgram(source="function Answer(){ " + body + "; return <Text>x</Text> }", parts=(), rows=None)
    started = perf_counter()
    with pytest.raises(ScriptFailure):
        program.render()
    assert perf_counter() - started < 5


@pytest.mark.parametrize("source", ["(" * 20000, "[" * 5000 + "]" * 5000, "<Stack>" * 3000, "a" * 40000],
                         ids=["parentheses", "brackets", "tags", "long"])
def test_hostile_source_is_refused(source):
    with pytest.raises(ScriptFailure):
        AnswerProgram(source=source, parts=(), rows=None).render()


@pytest.mark.parametrize("expression", [
    "''.__class__", "[].__init__", "(() => 1).__globals__", "Math.__dict__", "({}).__class__", "(1).real",
    "''.format", "[].append", "useState.__code__",
])
def test_scripts_never_see_python_attributes(expression):
    assert evaluate("typeof " + expression) == "undefined"


@pytest.mark.parametrize("name", ["require", "process", "fetch", "open", "eval", "Function", "globalThis", "window", "__import__"])
def test_scripts_have_no_host_access(name):
    assert evaluate("typeof " + name) == "undefined"


def test_one_unsupported_component_leaves_the_others():
    program = document(
        "Before.\n\n<script>\nconst [n, setN] = useState(2)\n</script>\n\n<Metric label=\"n\" value={n}/>\n\n"
        "<Text>{/regex/.test('x')}</Text>\n\nAfter."
    )
    tree = json.loads(program.render())
    assert [child["kind"] for child in tree["children"]] == ["markdown", "metric", "broken", "markdown"]


def test_component_shown_only_while_its_condition_holds():
    program = document(
        "Pick one.\n\n<script>\nconst [on, setOn] = useState(false)\n</script>\n\n"
        "<Button onClick={() => setOn(true)}>Show</Button>\n\n{on && <Text>Shown</Text>}"
    )
    first = json.loads(program.render())
    assert "Shown" not in json.dumps(first)
    button = next(child for child in first["children"] if child["kind"] == "button")
    assert "Shown" in program.activate(button["action"], None)


def test_state_returns_to_its_checkpoint():
    program = document(
        "<script>\nconst [n, setN] = useState(1)\n</script>\n\n<Button onClick={() => setN(n + 1)}>Add</Button>\n\n"
        "<Text>{'n=' + n}</Text>"
    )
    action = json.loads(program.render())["children"][0]["action"]
    checkpoint = program.checkpoint()
    assert "n=2" in program.activate(action, None)
    program.restore(checkpoint)
    assert "n=1" in program.render()


def test_attached_rows_are_readable():
    program = document("<Text>{rows[0].price * 2}</Text>", rows='[{"price": 80}]')
    assert json.loads(program.render())["children"][0]["text"] == "160"
