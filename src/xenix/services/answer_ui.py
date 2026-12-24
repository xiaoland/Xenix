"""Shared wire and display contract for interactive assistant answers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import sys

from ..config import get_app_paths, package_root

MARKER = "Xenix interactive answers v1"
RICH_MARKER = "Xenix interactive answers v1.1"
DOCUMENT_MARKER = "Xenix interactive answers v2"
INSTRUCTIONS = """
Xenix interactive answers v2
Write every answer as Markdown. For a simple question, a short Markdown answer is the whole reply.
When the user would benefit from trying alternatives or asks for interactive controls, the answer becomes a live document: keep writing Markdown and place components between paragraphs, each where it belongs in the explanation. A component starts on its own line with its tag. Put the state and figures the components share in a <script> block above the first component that uses it. Markdown paragraphs are fixed text, so state the conclusion and assumptions there, and put a sentence that should follow the user's choices in a Text component. Use the user's language for the UI. Example document:

Option Large fits this week's demand and stays within the 30 USD budget. Unit costs come from the latest supplier list.

<script>
const options = [{name:"Small", qty:2}, {name:"Large", qty:3}];
const [index, setIndex] = useState(0);
const selected = options[index];
const items = option => [{"Item":"A", "Qty":option.qty, "Cost (USD)":option.qty * 8}, {"Item":"B", "Qty":1, "Cost (USD)":4}];
const cost = option => items(option).reduce((sum,row) => sum + row["Cost (USD)"],0);
</script>

<Row>{options.map((o,i) => <Button selected={index===i} onClick={() => setIndex(i)}>{o.name}</Button>)}</Row>

<Row>
  <Metric label="Quantity" value={selected.qty+1} unit="units"/>
  <Metric label="Cost" value={cost(selected)} unit="USD" baseline={cost(options[0])} baselineLabel={options[0].name}/>
</Row>

<Progress label="Budget" value={cost(selected)} max={30} unit="USD"/>

The order below lists every item with its share of the cost.

<Disclosure label="Order details">
  <Table columns={["Item","Qty","Cost (USD)"]} rows={items(selected)} totals={["Qty","Cost (USD)"]} barColumn="Cost (USD)"/>
</Disclosure>

<Replies>
  <Reply text={"Go with the " + selected.name + " order and list what to buy."}/>
  <Reply attach text="Here is my own order list, redo this with it." label="Use my order list"/>
</Replies>

Scripts use standard JavaScript and useState; the desktop draws every component natively. Derive each figure that depends on a choice from the script's state, so every component stays consistent.
Stack and Row arrange children. Text displays plain children (optional heading={true}). Put short scenario Buttons in a Row with selected and onClick. For a decision, lead with one or two Metric components (label, numeric or short string value, optional unit and detail). For any comparison with an original scenario, put baseline={original.value} and baselineLabel on the current Metric, with both values as numbers (round with Math.round; the desktop formats them); the desktop calculates and displays the difference, including zero. Derive related figures from one source of truth. Delta (label, signed numeric value, unit) is for independent changes without a known baseline. Progress shows usage between 0 and max. Each result appears once.
Table holds up to 12 columns and 32 rows, so lay a wide grid out with its longer dimension as rows (hours as rows, weekdays as columns). It takes columns (strings) and rows, one object per row whose quoted keys are the column names, as in {"Item":"A","Cost (USD)":24}, holding raw numbers and strings; read a value back as row["Cost (USD)"]. Preserve names and string identifiers; the desktop adds thousands separators, totals and bars. Optional: totals names the additive numeric columns after the first, barColumn names one numeric column, highlight is a zero-based row index, onSelect(rowIndex) makes rows actionable. Keep the requested table visible and show the selected row's explanation and supporting numbers directly below it when requested. Use Disclosure with label for secondary details or alternative comparisons.
Each choice gets one control: Buttons in a Row suit up to about seven options, Select suits longer lists. Select takes label, options (string array), value (the option currently in state, so it always shows one of them) and onChange(value). Choice adds optional hints (one string per option); it is the control that can start unanswered, with value={null}. Slider takes label, integer min, max, value, optional aligned step and unit, onChange(number). Trend takes label, points (2–128 numeric [x,y] pairs with strictly increasing x), optional cursor (x) and step={true} for a staircase.
Users rarely type follow-ups, so after an analysis result or a question back to the user, end the reply with Replies holding 2–4 Reply components for the most likely next steps or answers, recommended one first. This works in any reply, including one that is otherwise plain Markdown. Reply takes text, the complete message the user would send next in their own words, and an optional short label. One click sends exactly that text, so write it as a request Xenix can carry out right now, derived from the current selections and the figures already known. When the next step needs the user's own data, give that Reply attach: the click lets the user pick files and sends the text with them.
Write the figures a script needs into it as constants, as in the example, taken from the supplied facts, tool results or sample data. To bind a table the user attached instead (at most 25 rows), open the script as <script data="ID"> with that attachment's dataset ID; the whole table arrives as rows (array of objects keyed by column name). Keep scripts compact.
"""

_FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})([^\n]*)$", re.MULTILINE)


def runtime_directory() -> Path:
    if getattr(sys, "frozen", False):
        return package_root() / "answer-ui"
    return package_root().parents[1] / ".runtime" / "answer-ui"


DISABLED_FILE = "interactive-answers.off"


def enabled() -> bool:
    return (
        os.environ.get("XENIX_GENERATIVE_UI") != "0"
        and not (get_app_paths().config / DISABLED_FILE).exists()
        and runtime_available()
    )


def runtime_available() -> bool:
    return (
        sys.platform == "win32"
        and (runtime_directory() / "node_modules/node-win-x64/bin/node.exe").is_file()
        and (runtime_directory() / "worker.cjs").is_file()
    )


@dataclass(frozen=True)
class InteractiveAnswer:
    """A v1 answer runs `source`; a v2 answer document runs its ordered `parts`."""

    prose: str = field(compare=False)
    source: str
    dataset_id: int | None = None
    load_rows: Callable[[], str | None] | None = field(default=None, compare=False, repr=False)
    row_count: int | None = None
    disabled: bool = False
    auto_start: bool = field(default=False, compare=False)
    parts: tuple[tuple[str, str], ...] = ()

    @property
    def document(self) -> bool:
        return bool(self.parts)


def interactive_prompt(system_prompt: str) -> str | None:
    """The interactive-answer marker a thread prompt carries, if any."""
    for marker in (DOCUMENT_MARKER, MARKER):
        if marker in system_prompt:
            return marker
    return None


def answer_started(text: str, marker: str | None) -> bool:
    """Whether complete streamed lines already show that this reply builds a live answer."""
    if marker == DOCUMENT_MARKER:
        return any(_COMPONENT_START.match(line) or _SCRIPT_START.match(line) for line in text.splitlines())
    return marker == MARKER and "xenix-ui" in text and split_answer(text) is not None


def preview_text(text: str, marker: str | None) -> str:
    """What a reply being written may show. A v1 reply shows only the prose before its xenix-ui block."""
    if marker != MARKER:
        return text
    fence = re.search(r"^ {0,3}(?:\x60{3,}|~{3,})\s*xenix-ui", text, re.MULTILINE)
    if fence:
        return text[: fence.start()].rstrip()
    # The last line may be the start of that block, still being written.
    head, _, last = text.rpartition("\n")
    return head.rstrip() if re.match(r" {0,3}(?:\x60|~)", last) else text


def parse_answer(text: str, system_prompt: str) -> InteractiveAnswer | None:
    marker = interactive_prompt(system_prompt)
    if marker == DOCUMENT_MARKER:
        return split_document(text)
    if marker == MARKER:
        return split_answer(text, allow_postscript=RICH_MARKER in system_prompt)
    return None


def visible_text(text: str, system_prompt: str) -> str:
    """The part of a committed answer that can be read without running it."""
    answer = parse_answer(text, system_prompt)
    return answer.prose if answer else text


def split_answer(text: str, *, allow_postscript: bool = False) -> InteractiveAnswer | None:
    """Hide only designated blocks. Multiple, invalid or unfinished blocks stay inert."""
    fence = ""
    parts: list[str] = []
    cursor = 0
    start = -1
    program = ""
    dataset_id = None
    valid = True
    for match in _FENCE.finditer(text):
        marker, label = match[1], match[2].strip()
        if fence:
            if label or not marker.startswith(fence):
                continue
            fence = ""
            if start >= 0:
                program = text[start:match.start()].strip()
                start = -1
                cursor = match.end()
            continue
        fence = marker
        # A misspelled Xenix fence must never gain execution authority.
        # Suppress recognizable Answer source in that case, leaving examples alone.
        if label.split(maxsplit=1)[:1] != ["xenix-ui"]:
            if not re.fullmatch(r"xen[a-z]{1,6}[-_]ui(?:\s+.*)?", label, re.IGNORECASE):
                continue
            if not re.match(r"\s*function\s+Answer\s*\(", text[match.end():]):
                continue
        parts.append(text[cursor:match.start()].strip("\r\n").rstrip())
        header = re.fullmatch(r"xenix-ui(?:\s+data=([1-9][0-9]{0,17}))?", label)
        valid = valid and len(parts) == 1 and header is not None
        dataset_id = int(header[1]) if header and header[1] else None
        start = match.end()
    if not parts:
        return None
    if start < 0:
        trailing = text[cursor:].strip()
        if trailing:
            parts.append(trailing)
            valid = valid and allow_postscript
    prose = "\n\n".join(part for part in parts if part)
    if not valid or start >= 0 or not prose or len(program) > 16_384:
        program = ""
    return InteractiveAnswer(prose, program, dataset_id)


# Answer documents (v2) ------------------------------------------------------

_FENCE_LINE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})")
_COMPONENT_START = re.compile(r"^ {0,3}<([A-Z][A-Za-z0-9]*)[\s/>]")
_SCRIPT_START = re.compile(r"^ {0,3}<script(?=[\s>])([^>]*)>", re.IGNORECASE)
_SCRIPT_DATA = re.compile(r"""^\s*data\s*=\s*(?:"([1-9][0-9]{0,17})"|'([1-9][0-9]{0,17})'|\{([1-9][0-9]{0,17})\})\s*$""")
_JSX_BEFORE = "(,=?:&|{[}>;"


def split_document(text: str) -> InteractiveAnswer | None:
    parts, dataset_id = _split_document(text, partial=False)
    return _document(parts, dataset_id)


def stream_parts(text: str) -> tuple[tuple[tuple[str, str], ...], int | None]:
    """Parts of an answer document that is still being written.

    The element being written becomes a "pending" part, and a half-typed tag line is held back.
    """
    newline = text.rfind("\n")
    if text[newline + 1:].lstrip(" ").startswith("<"):
        text = text[:newline + 1]
    parts, dataset_id = _split_document(text, partial=True)
    return tuple(parts), dataset_id


def _split_document(text: str, *, partial: bool) -> tuple[list[tuple[str, str]], int | None]:
    """Split a v2 answer into ordered Markdown, component and script parts.

    Code fences stay Markdown. A component starts a line with `<` and a capital letter and runs
    until its tag closes; a script runs from `<script>` to `</script>`. A document without either
    is an ordinary answer. An element that never closes keeps its paragraph as a broken part.
    """

    parts: list[tuple[str, str]] = []
    markdown: list[str] = []
    dataset_id: int | None = None
    fence = ""
    index = 0

    def flush() -> None:
        chunk = "".join(markdown).strip("\n")
        if chunk.strip():
            parts.append(("markdown", chunk))
        markdown.clear()

    while index < len(text):
        newline = text.find("\n", index)
        line_end = len(text) if newline < 0 else newline + 1
        line = text[index:line_end]
        opening = _FENCE_LINE.match(line)
        if fence:
            if opening and opening[1][0] == fence[0] and len(opening[1]) >= len(fence) and not line[opening.end():].strip():
                fence = ""
            markdown.append(line)
            index = line_end
            continue
        if opening:
            fence = opening[1]
            markdown.append(line)
            index = line_end
            continue
        script = _SCRIPT_START.match(line)
        if script:
            close = text.lower().find("</script>", index + script.end())
            if close < 0:
                flush()
                parts.append(("pending" if partial else "broken", text[index:]))
                break
            flush()
            data = _SCRIPT_DATA.match(script[1])
            if data:
                dataset_id = int(next(group for group in data.groups() if group))
            parts.append(("script", text[index + script.end():close]))
            index = close + len("</script>")
            continue
        if _COMPONENT_START.match(line):
            start = index + line.index("<")
            end = _element_end(text, start)
            flush()
            if end is None and partial:
                parts.append(("pending", text[start:]))
                break
            if end is None:
                blank = text.find("\n\n", start)
                end = len(text) if blank < 0 else blank
                parts.append(("broken", text[start:end]))
            else:
                parts.append(("jsx", text[start:end]))
            index = end
            continue
        markdown.append(line)
        index = line_end
    flush()
    return parts, dataset_id


def _document(parts: list[tuple[str, str]], dataset_id: int | None) -> InteractiveAnswer | None:
    if not any(kind != "markdown" for kind, _ in parts):
        return None
    prose = "\n\n".join(body for kind, body in parts if kind == "markdown")
    live = any(kind in {"jsx", "script"} for kind, _ in parts) and sum(len(body) for _, body in parts) <= 32_768
    return InteractiveAnswer(prose, "document" if live else "", dataset_id, parts=tuple(parts))


def _element_end(text: str, index: int) -> int | None:
    """Index just past the JSX element starting at `index`, or None if it never closes."""
    depth = 0
    while index < len(text):
        char = text[index]
        if char == "{":
            closed = _brace_end(text, index)
            if closed is None:
                return None
            index = closed
        elif text.startswith("</", index):
            close = text.find(">", index)
            if close < 0:
                return None
            depth -= 1
            index = close + 1
            if depth <= 0:
                return index
        elif char == "<" and (text.startswith("<>", index) or (index + 1 < len(text) and text[index + 1].isalpha())):
            tag = _tag_end(text, index + 1)
            if tag is None:
                return None
            index, self_closing = tag
            if not self_closing:
                depth += 1
            elif depth == 0:
                return index
        else:
            index += 1
    return None


def _tag_end(text: str, index: int) -> tuple[int, bool] | None:
    quote = ""
    while index < len(text):
        char = text[index]
        if quote:
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char == "{":
            closed = _brace_end(text, index)
            if closed is None:
                return None
            index = closed
            continue
        elif text.startswith("/>", index):
            return index + 2, True
        elif char == ">":
            return index + 1, False
        index += 1
    return None


def _brace_end(text: str, index: int) -> int | None:
    """Index just past the JavaScript expression in braces starting at `index`."""
    depth = 0
    while index < len(text):
        char = text[index]
        if char in "\"'\x60":
            index = _string_end(text, index)
            if index < 0:
                return None
            continue
        if text.startswith("//", index):
            newline = text.find("\n", index)
            index = len(text) if newline < 0 else newline
            continue
        if text.startswith("/*", index):
            close = text.find("*/", index + 2)
            if close < 0:
                return None
            index = close + 2
            continue
        if char == "<" and index + 1 < len(text) and (text[index + 1].isalpha() or text[index + 1] == ">"):
            before = text[:index].rstrip()
            if not before or before[-1] in _JSX_BEFORE or before.endswith("return"):
                closed = _element_end(text, index)
                if closed is None:
                    return None
                index = closed
                continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    return None


def _string_end(text: str, index: int) -> int:
    quote = text[index]
    index += 1
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == quote:
            return index + 1
        if quote == "\x60" and text.startswith("${", index):
            closed = _brace_end(text, index + 1)
            if closed is None:
                return -1
            index = closed
            continue
        if quote != "\x60" and char == "\n":
            return -1
        index += 1
    return -1
