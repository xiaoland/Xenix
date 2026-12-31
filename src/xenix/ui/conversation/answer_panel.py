"""Native view of one committed answer. Only a clicked Reply submits, through the conversation's normal path."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Callable

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QRadioButton,
    QSizePolicy, QSlider, QToolButton, QVBoxLayout, QWidget,
)

from ...services.answer_script import ScriptFailure
from ...services.answer_ui import InteractiveAnswer
from ..design import COLORS, GEOMETRY, style_button, style_input, style_panel, style_text, new_combo
from ..semantic_identity import identify
from .answer_runtime import (
    AnswerSession, Bar, Broken, Button, Choice, Delta, Disclosure, Document, Draft, Group, Markdown, Metric, Node,
    Reply, Replies, Select, Slider, Table, Text, Trend,
)
from .answer_widgets import AnswerTable, Figure, TrendPlot, display, plain


class AnswerPanel(QWidget):
    """The live part of a message. It runs as soon as the message is shown, in new and old conversations alike."""

    interacted = Signal()
    draft_requested = Signal(str)
    reply_requested = Signal(str, bool)

    def __init__(
        self, answer: InteractiveAnswer, parent: QWidget | None,
        markdown: Callable[[str], QWidget] | None = None,
    ) -> None:
        super().__init__(parent)
        self._markdown = markdown
        identify(self, "chat.answer.panel")
        self.answer = answer
        self.status = "stopped"
        self._session: AnswerSession | None = None
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 4, 0, 4)
        self._note = QLabel()
        style_text(self._note, "caption")
        self._note.setWordWrap(True)
        self._layout.addWidget(self._note)
        # An answer without any readable text offers to ask for one.
        self._ask = identify(QPushButton(), "chat.answer.ask")
        style_button(self._ask)
        self._ask.clicked.connect(
            lambda: self.draft_requested.emit(self.tr("Please explain the result in plain text, including the key figures."))
        )
        self._layout.addWidget(self._ask)
        self._body: _AnswerBody | None = None
        self._replied = False
        self._root: Node | Document | None = None
        self._focus: int | None = None
        self.start()

    def _translate(self) -> None:
        readable = bool(self.answer.prose or self.answer.document)
        self._ask.setVisible(not readable)
        self._ask.setText(self.tr("Draft a request for a text answer"))
        if not readable:
            self._note.setText(self.tr("This answer has no readable explanation."))
        elif self.status == "unavailable":
            self._note.setText(self.tr("Interaction unavailable. You can still ask a follow-up below."))
        else:
            self._note.clear()
        self._note.setVisible(bool(self._note.text()))

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            if self.status == "ready" and self._root is not None:
                self._render(self._root)
            else:
                self._translate()
        super().changeEvent(event)

    @property
    def live(self) -> bool:
        """An answer document is on screen and shows the message text itself."""
        return self._body is not None and self.answer.document

    def rehost(self, markdown: Callable[[str], QWidget]) -> None:
        """Move into a rebuilt message: its text views now come from that message."""
        self._markdown = markdown
        if self._root is not None:
            self._render(self._root)

    def start(self) -> None:
        if self._session is not None:
            return
        try:
            if not self.answer.source:
                raise ScriptFailure("invalid")
            self._session = AnswerSession(self.answer)
            root = self._session.render()
        except ScriptFailure:
            self.stop("unavailable")
            return
        self._render(root)

    def stop(self, status: str = "stopped") -> None:
        self._session = None
        if self._body is not None:
            self._body.hide()
            self._body.deleteLater()
            self._body = None
        self._root = None
        self._focus = None
        self.status = status
        self._translate()

    def _activate(self, action: int, value: int | str | None = None) -> None:
        if self.status != "ready" or self._body is None:
            return
        self.interacted.emit()
        focused = QApplication.focusWidget()
        controls = self._body.controls
        self._focus = controls.index(focused) if focused in controls else None
        self.status = "updating"
        # The control that sent this is replaced by the result, so let its own event finish first.
        QTimer.singleShot(0, self, lambda: self._update(action, value))

    def _update(self, action: int, value: int | str | None) -> None:
        if self._session is None or self._root is None:
            return
        try:
            root = self._session.activate(action, value)
        except ScriptFailure:
            root = self._root
        self._render(root)

    def _reply(self, text: str, attach: bool) -> None:
        if self._replied:
            return
        self._replied = not attach
        self.reply_requested.emit(text, attach)

    def _render(self, root: Node | Document) -> None:
        previous = self._body
        if previous is not None:
            previous.hide()
            previous.deleteLater()
        self._root = root
        self._body = _AnswerBody(
            root, self.tr("Add to follow-up"), previous,
            markdown=self._markdown, broken_label=self.tr("This part of the answer could not be shown."),
        )
        self._body.activated.connect(self._activate)
        self._body.draft_requested.connect(self.draft_requested.emit)
        self._body.reply_requested.connect(self._reply)
        if self._replied:
            self._body.close_replies()
        self._layout.addWidget(self._body)
        self._body.show()
        self.status = "ready"
        self._translate()
        if self._focus is not None and self._focus < len(self._body.controls):
            self._body.controls[self._focus].setFocus()
        self._focus = None


class _AnswerBody(QFrame):
    """One render tree. Restore local edits and disclosures by label and occurrence, in traversal order."""

    activated = Signal(int, object)
    draft_requested = Signal(str)
    reply_requested = Signal(str, bool)

    def __init__(
        self, root: Node | Document, draft_label: str, previous: _AnswerBody | None,
        *, markdown: Callable[[str], QWidget] | None = None, broken_label: str = "",
    ) -> None:
        super().__init__()
        self._markdown = markdown
        self._broken_label = broken_label
        self.controls: list[QWidget] = []
        self._replies: list[QPushButton] = []
        self._draft_label = draft_label
        self._entries: dict[str, deque[str]] = defaultdict(deque)
        self._expanded: dict[str, deque[bool]] = defaultdict(deque)
        if previous is not None:
            for control in previous.controls:
                if isinstance(control, QLineEdit):
                    self._entries[control.accessibleName()].append(control.text())
                elif isinstance(control, QToolButton):
                    self._expanded[control.accessibleName()].append(control.isChecked())

        layout = QVBoxLayout(self)
        if isinstance(root, Document):
            # A document flows with the message: prose and components in the order they were written.
            identify(self, "chat.answer.document")
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(GEOMETRY.content_gap)
            shown: Node | None = None
            for child in root.children:
                # A component whose condition does not hold takes no space; a run of failures is said once.
                empty = isinstance(child, Group) and not child.children or isinstance(child, Text) and not child.text.strip()
                if empty or isinstance(child, Broken) and isinstance(shown, Broken):
                    continue
                self._build(layout, child)
                shown = child
        else:
            style_panel(self)
            padding = GEOMETRY.panel_padding
            layout.setContentsMargins(padding, padding, padding, padding)
            self._build(layout, root)
        self._entries.clear()
        self._expanded.clear()

    def _build(self, layout: QBoxLayout, node: Node) -> None:
        if isinstance(node, Group):
            self._group(layout, node)
        elif isinstance(node, Markdown):
            view = self._markdown(node.text) if self._markdown is not None else plain(node.text, "body")
            layout.addWidget(identify(view, "chat.answer.markdown"))
        elif isinstance(node, Broken):
            layout.addWidget(identify(plain(self._broken_label, "caption"), "chat.answer.broken"))
        elif isinstance(node, Text):
            layout.addWidget(identify(plain(node.text, "heading" if node.heading else "body"), "chat.answer.text"))
        elif isinstance(node, Button):
            self._button(layout, node)
        elif isinstance(node, Draft):
            self._draft(layout, node)
        elif isinstance(node, Reply):
            self._reply(layout, node)
        elif isinstance(node, Replies):
            replies = QVBoxLayout()
            replies.setSpacing(GEOMETRY.content_gap)
            layout.addLayout(replies)
            for reply in node.children:
                self._reply(replies, reply)
        elif isinstance(node, Disclosure):
            self._disclosure(layout, node)
        elif isinstance(node, Choice):
            self._options(layout, node)
        elif isinstance(node, (Select, Slider)):
            self._field(layout, node)
        elif isinstance(node, (Metric, Delta, Bar)):
            layout.addWidget(Figure(node))
        elif isinstance(node, Trend):
            layout.addWidget(plain(node.label, "caption"))
            layout.addWidget(TrendPlot(node))
        elif isinstance(node, Table):
            table = AnswerTable(node)
            if node.action is not None:
                table.row_activated.connect(lambda row: self.activated.emit(node.action, row))
                self.controls.append(table)
            layout.addWidget(table)

    def _group(self, layout: QBoxLayout, node: Group) -> None:
        if node.kind == "row":
            row = _Row()
            layout.addWidget(row)
            group = row.items
        else:
            group = QVBoxLayout()
            group.setSpacing(GEOMETRY.content_gap)
            layout.addLayout(group)
        for child in node.children:
            self._build(group, child)
        if node.kind == "row":
            for i in range(group.count()):
                item = group.itemAt(i)
                if not isinstance(item.widget(), QPushButton):
                    group.setStretch(i, 1)

    def _button(self, layout: QBoxLayout, node: Button) -> None:
        button = identify(QPushButton(node.label.replace("&", "&&")), "chat.answer.choice")
        button.setAccessibleName(node.label)
        style_button(button, "quiet")
        button.setCheckable(True)
        button.setChecked(node.selected)
        button.setStyleSheet(button.styleSheet() + f"""
            QPushButton:checked {{ border-bottom: 2px solid {COLORS.action};
                border-radius: 0; font-weight: 600; }}
        """)
        button.clicked.connect(lambda: self.activated.emit(node.action, None))
        self.controls.append(button)
        layout.addWidget(button)

    def _reply(self, layout: QBoxLayout, node: Reply) -> None:
        label = node.label or node.text
        reply = identify(QPushButton(label.replace("&", "&&")), "chat.answer.reply")
        reply.setAccessibleName(label)
        reply.setToolTip(node.text if node.label else "")
        style_button(reply)

        def send() -> None:
            # One answer offers one next step: the first click sends, the rest stay as a record.
            # A reply that attaches files stays open until the user has picked them.
            if not node.attach:
                self.close_replies()
            self.reply_requested.emit(node.text, node.attach)

        reply.clicked.connect(send)
        self._replies.append(reply)
        self.controls.append(reply)
        layout.addWidget(reply)

    def close_replies(self) -> None:
        for button in self._replies:
            button.setEnabled(False)

    def _draft(self, layout: QBoxLayout, node: Draft) -> None:
        draft = identify(QPushButton(self._draft_label), "chat.answer.draft")
        style_button(draft, "primary")
        if node.prompt:
            entry = identify(QLineEdit(), "chat.answer.custom")
            style_input(entry)
            entry.setPlaceholderText(node.prompt)
            entry.setAccessibleName(node.prompt)
            entry.setMaxLength(512)
            draft.setEnabled(False)
            entry.textChanged.connect(lambda text: draft.setEnabled(bool(text.strip())))
            draft.clicked.connect(lambda: self.draft_requested.emit(f"{entry.text().strip()}\n{node.text}"))
            if self._entries[node.prompt]:
                entry.setText(self._entries[node.prompt].popleft())
            self.controls.append(entry)
            layout.addWidget(entry)
        else:
            draft.clicked.connect(lambda: self.draft_requested.emit(node.text))
        self.controls.append(draft)
        layout.addWidget(draft, 0, Qt.AlignmentFlag.AlignRight)

    def _disclosure(self, layout: QBoxLayout, node: Disclosure) -> None:
        toggle = identify(QToolButton(), "chat.answer.disclosure")
        toggle.setText(node.label.replace("&", "&&"))
        toggle.setAccessibleName(node.label)
        toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        toggle.setCheckable(True)
        style_button(toggle, "quiet", compact=True)
        content = identify(QWidget(), "chat.answer.details")
        details = QVBoxLayout(content)
        details.setContentsMargins(0, 0, 0, 0)
        saved = self._expanded[node.label]
        toggle.setChecked(saved.popleft() if saved else node.open)
        self.controls.append(toggle)
        for child in node.children:
            self._build(details, child)

        def expand(opened: bool) -> None:
            toggle.setArrowType(Qt.ArrowType.DownArrow if opened else Qt.ArrowType.RightArrow)
            content.setVisible(opened)

        toggle.toggled.connect(expand)
        expand(toggle.isChecked())
        layout.addWidget(toggle, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(content)

    def _options(self, layout: QBoxLayout, node: Choice) -> None:
        options = identify(QWidget(), "chat.answer.options")
        options.setAccessibleName(node.label)
        group = QVBoxLayout(options)
        group.setContentsMargins(0, 0, 0, 0)
        group.addWidget(plain(node.label, "heading"))
        for i, option in enumerate(node.options):
            radio = identify(QRadioButton(option.replace("&", "&&")), "chat.answer.option")
            radio.setAccessibleName(option)
            radio.setChecked(option == node.value)
            style_text(radio)
            radio.toggled.connect(lambda checked, value=option: checked and self.activated.emit(node.action, value))
            self.controls.append(radio)
            group.addWidget(radio, 0, Qt.AlignmentFlag.AlignLeft)
            if node.hints:
                radio.setAccessibleDescription(node.hints[i])
                hint = plain(node.hints[i], "caption")
                hint.setIndent(22)
                group.addWidget(hint)
        layout.addWidget(options)

    def _field(self, layout: QBoxLayout, node: Select | Slider) -> None:
        field = QWidget()
        stack = QVBoxLayout(field)
        stack.setContentsMargins(0, 0, 0, 0)
        label = plain(node.label)
        stack.addWidget(label)
        if isinstance(node, Select):
            control = identify(new_combo(), "chat.answer.select")
            control.addItems(node.options)
            control.setCurrentText(node.value)
            control.textActivated.connect(lambda value: self.activated.emit(node.action, value))
        else:
            control = identify(QSlider(Qt.Orientation.Horizontal), "chat.answer.slider")
            control.setRange(0, (node.max - node.min) // node.step)
            control.setValue((node.value - node.min) // node.step)

            def preview(index: int) -> None:
                reading = display(node.min + index * node.step, node.unit)
                label.setText(f"{node.label}    {reading}")
                control.setAccessibleDescription(reading)

            preview(control.value())
            control.setTracking(False)
            control.sliderMoved.connect(preview)
            control.valueChanged.connect(lambda index: self.activated.emit(node.action, node.min + index * node.step))
        control.setAccessibleName(node.label)
        label.setBuddy(control)
        self.controls.append(control)
        stack.addWidget(control)
        layout.addWidget(field)


class _Row(QWidget):
    """Use the actual column width, including when nested inside another row."""

    def __init__(self):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.items = QHBoxLayout(self)
        self.items.setContentsMargins(0, 0, 0, 0)
        self.items.setSpacing(GEOMETRY.control_gap)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        group = self.items
        width = group.spacing() * (group.count() - 1)
        for i in range(group.count()):
            item = group.itemAt(i)
            button = isinstance(item.widget(), QPushButton)
            width += max(item.minimumSize().width(), item.sizeHint().width() if button else 156)
        group.setDirection(
            QBoxLayout.Direction.TopToBottom if width > self.width() else QBoxLayout.Direction.LeftToRight
        )
