"""Inline actions for step-budget confirmation."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton

from ..design import style_button, style_panel
from ..semantic_identity import identify


class StepConfirmation(QFrame):
    continue_requested = Signal()
    stop_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("stepConfirmationBar")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        style_panel(self, "warning", compact=True)
        step_confirmation_layout = QHBoxLayout(self)
        step_confirmation_layout.setContentsMargins(10, 8, 10, 8)
        step_confirmation_layout.setSpacing(8)

        self.label = QLabel()
        self.label.setObjectName("stepConfirmationLabel")
        self.label.setWordWrap(True)

        self.continue_button = QPushButton()
        identify(self.continue_button, "chat.step-budget.continue")
        self.continue_button.setObjectName("stepContinueButton")
        style_button(self.continue_button, "primary")
        self.continue_button.clicked.connect(self.continue_requested.emit)

        self.stop_button = QPushButton()
        identify(self.stop_button, "chat.step-budget.stop")
        self.stop_button.setObjectName("stepStopButton")
        style_button(self.stop_button, "destructive")
        self.stop_button.clicked.connect(self.stop_requested.emit)

        step_confirmation_layout.addWidget(self.label, 1)
        step_confirmation_layout.addWidget(self.continue_button, 0, Qt.AlignmentFlag.AlignVCenter)
        step_confirmation_layout.addWidget(self.stop_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.hide()
