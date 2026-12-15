"""Private styled-panel container for assembling settings content widgets."""

from __future__ import annotations

from PySide6.QtWidgets import QFrame, QVBoxLayout, QWidget

from ..design import style_panel


class Card(QFrame):
    def __init__(self, content: QWidget) -> None:
        super().__init__()
        style_panel(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.addWidget(content)
