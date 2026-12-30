"""Run an interactive answer and validate its components before they can create any native controls."""

from __future__ import annotations

import json
import math
from itertools import pairwise
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, ValidationError, model_validator

from ...services.answer_script import AnswerProgram, ScriptFailure
from ...services.answer_ui import InteractiveAnswer

Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Action = Annotated[int, Field(ge=0, lt=96)]
Number = Annotated[int | float, Field(ge=-9_007_199_254_740_991, le=9_007_199_254_740_991)]
Cell = Annotated[str, StringConstraints(max_length=256)] | Number
Unit = Annotated[str, StringConstraints(max_length=24)]


class Element(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class Text(Element):
    kind: Literal["text"]
    text: str = Field(max_length=2048)
    heading: bool = False


class Button(Element):
    kind: Literal["button"]
    label: Label
    action: Action
    selected: bool = False


class Draft(Element):
    kind: Literal["draft"]
    prompt: Label | None = None
    text: str = Field(min_length=1, max_length=1024)


class Reply(Element):
    """A complete next message. Only the user's click sends it; the answer script cannot."""

    kind: Literal["reply"]
    text: str = Field(min_length=1, max_length=512)
    label: Label | None = None
    attach: bool = False


class Replies(Element):
    """The answer's closing next steps; the first click sends one of them."""

    kind: Literal["replies"]
    children: list[Reply] = Field(min_length=1, max_length=6)


class Select(Element):
    kind: Literal["select"]
    label: Label
    action: Action
    options: list[Label] = Field(min_length=1, max_length=50)
    value: Label

    @model_validator(mode="after")
    def valid_choice(self) -> Select:
        if self.value not in self.options:
            raise ValueError("unavailable selection")
        return self


class Choice(Element):
    kind: Literal["choice"]
    label: Label
    action: Action
    options: list[Label] = Field(min_length=1, max_length=12)
    hints: list[Label] = Field(default_factory=list, max_length=12)
    value: Label | None = None

    @model_validator(mode="after")
    def valid_options(self) -> Choice:
        if self.hints and len(self.hints) != len(self.options):
            raise ValueError("provide one hint per option")
        if self.value is not None and self.value not in self.options:
            raise ValueError("unavailable selection")
        return self


class Slider(Element):
    kind: Literal["slider"]
    label: Label
    action: Action
    min: int = Field(ge=-1_000_000_000)
    max: int = Field(le=1_000_000_000)
    value: int
    step: int = Field(default=1, ge=1, le=1_000_000_000)
    unit: Unit = ""

    @model_validator(mode="after")
    def valid_range(self) -> Slider:
        if not self.min <= self.value <= self.max or self.min == self.max:
            raise ValueError("invalid slider range")
        if (self.max - self.min) % self.step or (self.value - self.min) % self.step:
            raise ValueError("slider value and bounds must align with step")
        return self


class Metric(Element):
    kind: Literal["metric"]
    label: Label
    value: Number | Label
    unit: Unit = ""
    baseline: Number | None = None
    baselineLabel: Label | None = None
    detail: Label | None = None

    @model_validator(mode="after")
    def valid_comparison(self) -> Metric:
        if self.baseline is not None and isinstance(self.value, str):
            # toFixed() hands back digits as a string; a comparison reads them as the number they show.
            try:
                number = float(self.value.replace(",", ""))
            except ValueError:
                raise ValueError("a comparison needs a numeric value") from None
            if not math.isfinite(number):
                raise ValueError("a comparison needs a numeric value")
            self.value = number
        return self


class Delta(Element):
    kind: Literal["delta"]
    label: Label
    value: Number
    unit: Unit = ""


class Bar(Element):
    kind: Literal["bar"]
    label: Label
    value: Number = Field(ge=0)
    max: Number = Field(gt=0)
    unit: Unit = ""

    @model_validator(mode="after")
    def valid_bar(self) -> Bar:
        if self.value > self.max:
            raise ValueError("value exceeds maximum")
        return self


class Trend(Element):
    kind: Literal["trend"]
    label: Label
    points: list[tuple[Number, Number]] = Field(min_length=2, max_length=128)
    cursor: Number | None = None
    step: bool = False

    @model_validator(mode="after")
    def ordered(self) -> Trend:
        if any(a[0] >= b[0] for a, b in pairwise(self.points)):
            raise ValueError("trend needs increasing x coordinates")
        if self.cursor is not None and not self.points[0][0] <= self.cursor <= self.points[-1][0]:
            raise ValueError("cursor outside trend")
        return self


class Table(Element):
    kind: Literal["table"]
    columns: list[Label] = Field(min_length=1, max_length=12)
    rows: list[list[Cell]] = Field(max_length=32)
    totals: list[int] = Field(default_factory=list, max_length=11)
    barColumn: int | None = None
    highlight: int | None = None
    action: Action | None = None

    @model_validator(mode="after")
    def valid_width(self) -> Table:
        if any(len(row) != len(self.columns) for row in self.rows):
            raise ValueError("wrong table width")
        if self.highlight is not None and not 0 <= self.highlight < len(self.rows):
            raise ValueError("invalid highlighted row")
        if 0 in self.totals:
            raise ValueError("first column names the total")
        numeric = set(self.totals)
        if self.barColumn is not None:
            numeric.add(self.barColumn)
        for col in numeric:
            if not 0 <= col < len(self.columns) or any(isinstance(row[col], str) for row in self.rows):
                raise ValueError("totals and bars need numeric columns")
        return self


class Markdown(Element):
    """A static paragraph run of an answer document, rendered like the message text."""

    kind: Literal["markdown"]
    text: str = Field(max_length=32_768)


class Broken(Element):
    """A part of an answer document that could not be shown."""

    kind: Literal["broken"]


class Group(Element):
    kind: Literal["stack", "row"]
    children: list[Node] = Field(max_length=48)


class Disclosure(Element):
    kind: Literal["disclosure"]
    label: Label
    open: bool = False
    children: list[Node] = Field(min_length=1, max_length=48)


Node = Annotated[
    Group | Disclosure | Markdown | Broken | Text | Button | Draft | Reply | Replies | Select | Choice | Slider | Bar | Metric | Delta | Trend | Table,
    Field(discriminator="kind"),
]
Group.model_rebuild()
Disclosure.model_rebuild()
_TREE = TypeAdapter(Node)


class Document(Element):
    kind: Literal["document"]
    children: list[Node] = Field(max_length=96)


def validated_document(payload: str) -> Document:
    """Validate each top-level part on its own so one invalid component only breaks itself."""
    raw = json.loads(payload)
    if not isinstance(raw, dict) or raw.get("kind") != "document" or not isinstance(raw.get("children"), list):
        raise ValueError("not an answer document")
    children: list[Node] = []
    for child in raw["children"]:
        try:
            children.append(validated_tree(json.dumps(child)))
        except (ValidationError, ValueError):
            children.append(Broken(kind="broken"))
    document = Document(kind="document", children=children)
    _check_limits(document, 160)
    return document


def validated_tree(payload: str) -> Node:
    root = _TREE.validate_json(payload)
    _check_limits(root)
    return root


def _check_limits(root: Node | Document, limit: int = 96) -> None:
    pending: list[tuple[Node | Document, int]] = [(root, 1)]
    count = 0
    while pending:
        node, depth = pending.pop()
        count += 1
        if depth > 8 or count > limit:
            raise ValueError("answer exceeds native layout limits")
        if isinstance(node, (Group, Disclosure, Replies, Document)):
            pending.extend((child, depth + 1) for child in node.children)


class AnswerSession:
    """One running answer: turns its script output into validated components and keeps its state."""

    def __init__(self, answer: InteractiveAnswer) -> None:
        rows = None
        if answer.load_rows is not None:
            rows = answer.load_rows()
            if rows is None:
                raise ScriptFailure("attachment")
        self._document = answer.document
        self._program = AnswerProgram(source=answer.source, parts=answer.parts, rows=rows)

    def render(self) -> Node | Document:
        return self._validated(self._program.render())

    def activate(self, action: int, value: int | str | None) -> Node | Document:
        """Run a control. When that fails, the answer stays as it was."""
        checkpoint = self._program.checkpoint()
        try:
            return self._validated(self._program.activate(action, value))
        except ScriptFailure:
            self._program.restore(checkpoint)
            raise

    def _validated(self, tree: str) -> Node | Document:
        try:
            return validated_document(tree) if self._document else validated_tree(tree)
        except (ValidationError, ValueError):
            raise ScriptFailure("invalid") from None
