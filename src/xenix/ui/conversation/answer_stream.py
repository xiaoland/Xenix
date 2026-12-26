"""Live view of an answer document while the model is still writing it."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtWidgets import QVBoxLayout, QWidget

from ...services import answer_ui
from ...services.answer_script import ScriptFailure
from ...services.answer_ui import InteractiveAnswer
from ..design import GEOMETRY
from ..semantic_identity import identify
from .answer_panel import _AnswerBody
from .answer_runtime import AnswerSession, Document, Node
from .shimmer import ShimmerBlock
from .widgets.text import MarkdownView


class AnswerStream(QWidget):
    """Shows the written parts in order: prose as it arrives, finished components rendered, the rest shimmering.

    Finished scripts and components are run together again as more of them arrive.
    The preview cannot be operated; the committed answer replaces it.
    """

    def __init__(self, markdown: Callable[[], MarkdownView], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        identify(self, "chat.answer.stream")
        self._markdown = markdown
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(GEOMETRY.content_gap)
        self._slots: list[tuple[str, str, QWidget]] = []
        self._rendered: dict[str, Node] = {}
        self._loaded: tuple[tuple[str, str], ...] = ()

    def set_answer_text(self, text: str) -> None:
        parts, dataset_id = answer_ui.stream_parts(text)
        visible = [(kind, body) for kind, body in parts if kind != "script"]
        for index, (kind, body) in enumerate(visible):
            partial = index == len(visible) - 1 and kind == "markdown"
            self._place(index, kind, body, partial)
        while len(self._slots) > len(visible):
            _, _, widget = self._slots.pop()
            self._layout.removeWidget(widget)
            widget.deleteLater()
        finished = tuple(part for part in parts if part[0] in {"script", "jsx"})
        # Bound attachment rows reach the answer only after it is committed.
        if any(kind == "jsx" for kind, _ in finished) and finished != self._loaded and dataset_id is None:
            self._run(finished)

    def _place(self, index: int, kind: str, body: str, partial: bool) -> None:
        if index < len(self._slots):
            old_kind, old_body, widget = self._slots[index]
            if kind == "markdown" and isinstance(widget, MarkdownView):
                widget.set_markdown(body, partial=partial)
                self._slots[index] = (kind, body, widget)
                return
            if old_kind == kind and old_body == body:
                return
            self._layout.removeWidget(widget)
            widget.deleteLater()
        if kind == "markdown":
            widget = self._markdown()
            widget.set_markdown(body, partial=partial)
        elif kind == "jsx" and body in self._rendered:
            widget = self._component(self._rendered[body])
        else:
            widget = identify(ShimmerBlock(self), "chat.answer.pending")
        if index < len(self._slots):
            self._slots[index] = (kind, body, widget)
        else:
            self._slots.append((kind, body, widget))
        self._layout.insertWidget(index, widget)
        widget.show()

    def _component(self, node: Node) -> QWidget:
        body = _AnswerBody(Document(kind="document", children=[node]), "", None)
        body.setEnabled(False)
        return body

    def _run(self, parts: tuple[tuple[str, str], ...]) -> None:
        self._loaded = parts
        try:
            root = AnswerSession(InteractiveAnswer("", "document", parts=parts)).render()
        except ScriptFailure:
            return  # the placeholders stay; the committed answer decides
        assert isinstance(root, Document)
        components = [body for kind, body in parts if kind == "jsx"]
        for body, node in zip(components, root.children, strict=True):
            # A component that only works with a later script keeps its placeholder until the end.
            if node.kind != "broken":
                self._rendered[body] = node
        for index, (kind, body, widget) in enumerate(self._slots):
            if kind == "jsx" and body in self._rendered and isinstance(widget, ShimmerBlock):
                self._layout.removeWidget(widget)
                widget.deleteLater()
                replacement = self._component(self._rendered[body])
                self._slots[index] = (kind, body, replacement)
                self._layout.insertWidget(index, replacement)
                replacement.show()
