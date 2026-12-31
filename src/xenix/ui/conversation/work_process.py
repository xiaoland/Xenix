"""A run of adjacent tools. Each tool keeps its own live result and disclosure."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QToolButton, QVBoxLayout, QWidget

from ...services.agent import ChatbotEventStatus
from ..design import style_button
from ..icons import chevron_icon
from .widgets import ToolCallItem


class WorkProcess(QWidget):
    opened = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.steps: list[ToolCallItem] = []
        self._expanded: bool | None = None
        self._toggle = QToolButton(self)
        self._toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self._toggle.setCheckable(True)
        self._toggle.clicked.connect(self._choose)
        style_button(self._toggle, "quiet", compact=True)
        self._body = QVBoxLayout(self)
        self._body.setContentsMargins(0, 0, 0, 0)
        self._body.setSpacing(2)
        self._body.addWidget(self._toggle, 0, Qt.AlignmentFlag.AlignLeft)

    def append(self, step: ToolCallItem) -> None:
        self.steps.append(step)
        self._body.addWidget(step)
        self.refresh()

    def remove(self, step: ToolCallItem) -> None:
        self.steps.remove(step)
        self._body.removeWidget(step)
        self.refresh()

    @property
    def expansion_choice(self) -> bool | None:
        return self._expanded

    def restore_choice(self, expanded: bool | None) -> None:
        self._expanded = expanded
        self.refresh()

    def _choose(self, expanded: bool) -> None:
        if expanded:
            self.opened.emit()
        self.restore_choice(expanded)

    def refresh(self) -> None:
        count = len(self.steps)
        self._toggle.setVisible(count > 1)
        failed = sum(step.status == ChatbotEventStatus.FAILED for step in self.steps)
        attention = next((step for step in reversed(self.steps) if step.status != ChatbotEventStatus.COMPLETED), None)
        automatic = attention is not None or any(step.details_expanded for step in self.steps)
        expanded = count < 2 or (self._expanded if self._expanded is not None else automatic)
        text = self.tr("Work process, {count} steps").format(count=count)
        if failed:
            text = self.tr("Work process, {count} steps, {failed} failed").format(count=count, failed=failed)
        elif attention and attention.status == ChatbotEventStatus.CANCELLED:
            text = self.tr("Work process cancelled")
        elif not expanded and attention:
            text = attention.summary
        self._toggle.setText(text)
        self._toggle.setIcon(chevron_icon(expanded=expanded))
        self._toggle.setChecked(expanded)
        for step in self.steps:
            step.setVisible(expanded)

    def retranslate_ui(self) -> None:
        for step in self.steps:
            step.retranslate_ui()
        self.refresh()
