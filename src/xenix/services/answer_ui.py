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
INSTRUCTIONS = """
Xenix interactive answers v1.1
Give a useful short Markdown answer first, including the conclusion, assumptions and any deliverable links. For a simple question, stop there. When the user would benefit from trying alternatives or asks for interactive controls, append ONE live JSX block as the very last part of the answer. Use their language for the UI. Example syntax:

```xenix-ui
function Answer() {
  const options = [{name:"Small", qty:2}, {name:"Large", qty:3}];
  const [index, setIndex] = useState(0);
  const selected = options[index];
  const items = option => [["A", option.qty, option.qty * 8], ["B", 1, 4]];
  const cost = option => items(option).reduce((sum,row) => sum + row[2],0);
  return <Stack>
    <Row>{options.map((o,i) => <Button selected={index===i} onClick={() => setIndex(i)}>{o.name}</Button>)}</Row>
    <Row>
      <Metric label="Quantity" value={selected.qty+1} unit="units"/>
      <Metric label="Cost" value={cost(selected)} unit="USD" baseline={cost(options[0])} baselineLabel={options[0].name}/>
    </Row>
    <Progress label="Budget" value={cost(selected)} max={30} unit="USD"/>
    <Disclosure label="Order details">
      <Table columns={["Item","Qty","Cost (USD)"]} rows={items(selected)} totals={[1,2]} barColumn={2}/>
    </Disclosure>
    <Draft text={"Please check the " + selected.name + " order."}/>
  </Stack>;
}
```

Use only standard JavaScript, JSX and useState in function Answer(). No imports, React object, HTML, styles, timers, network or host APIs. Use the user's real inputs or computed results. Update all dependent values and the follow-up when a choice changes.
Stack and Row arrange children. Text displays plain children (optional heading={true}). Put short scenario Buttons in a Row with selected and onClick. For a decision, lead with one or two Metric components (label, numeric or short string value, optional unit and detail). For any comparison with an original scenario, put baseline={original.value} and baselineLabel on the current Metric. The desktop calculates and displays the difference, including zero. Never store a separate difference in scenario data. Derive related figures from one source of truth. Delta (label, signed numeric value, unit) is for independent changes without a known baseline. Progress shows usage between 0 and max. Avoid repeating the same result.
Table takes columns (strings) and rows (arrays of raw numbers and strings). Preserve names and string identifiers. Leave thousands separators, totals and bars to the host. Optional zero-based indices: totals is an array of additive numeric column indices excluding column 0, barColumn is one numeric column, highlight is a row, onSelect(rowIndex) makes rows actionable. Keep the requested table visible. Show the selected row’s explanation and supporting numbers directly below the table when requested. Use Disclosure with label for secondary details or alternative comparisons.
Select takes label, options (string array), value and onChange(value). Choice adds optional hints (one string per option) and can start with value={null}. Slider takes label, integer min, max, value, optional aligned step and unit, onChange(number). Trend takes label, points (2–128 numeric [x,y] pairs with strictly increasing x), optional cursor (x) and step={true} for a staircase. Draft takes text for an editable follow-up, never auto-sends. Optional prompt requests a short custom rule before prefilling the composer. That input stays local and is not available in JSX.
For a user-attached table of at most 25 rows, add data=ID after xenix-ui on the opening line to bind the whole table as rows (array of objects keyed by column name). Only use an actual attachment dataset ID. Otherwise calculate from the supplied facts or computed results. Keep the code compact. Spell the opening fence exactly xenix-ui. End immediately after the closing triple backticks.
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
    prose: str = field(compare=False)
    source: str
    dataset_id: int | None = None
    load_rows: Callable[[], str | None] | None = field(default=None, compare=False, repr=False)
    row_count: int | None = None
    disabled: bool = False
    auto_start: bool = field(default=False, compare=False)


def visible_text(text: str, system_prompt: str) -> str:
    """The part of a committed answer that can be read without running it."""
    answer = split_answer(text, allow_postscript=RICH_MARKER in system_prompt) if MARKER in system_prompt else None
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
