"""Greeting and starter prompts around an empty conversation's composer."""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import QGridLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..design import COLORS, GEOMETRY, style_button, style_text
from ..icons import icon
from ..semantic_identity import identify, identify_repeated_item

_STARTERS = (("trends", "ph.chart-line-up"), ("clean", "ph.table"), ("forecast", "ph.trend-up"), ("knowledge", "ph.books"))


class DraftWelcome(QWidget):
    """A confident first screen: what to do here, said once, above the composer."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        identify(self, "chat.draft.welcome")
        self._title = QLabel(self)
        style_text(self._title, "title")
        font = self._title.font()
        font.setPointSizeF(font.pointSizeF() * 1.45)
        self._title.setFont(font)
        self._title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._title.setWordWrap(True)
        self._subtitle = QLabel(self)
        style_text(self._subtitle, "body")
        self._subtitle.setStyleSheet(f"color: {COLORS.muted};")
        self._subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._subtitle.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, GEOMETRY.content_gap)
        layout.setSpacing(GEOMETRY.control_gap)
        layout.addWidget(self._title)
        layout.addWidget(self._subtitle)
        self.retranslate_ui()

    def retranslate_ui(self) -> None:
        self._title.setText(self.tr("What would you like to analyze today?"))
        self._subtitle.setText(self.tr(
            "Add a spreadsheet or document and ask in plain words. "
            "Xenix cleans the data, runs the analysis and explains what it finds."
        ))

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)


class DraftStarters(QWidget):
    """Starter cards fill the composer with an editable request; nothing is sent until the user does."""

    prompt_chosen = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        identify(self, "chat.draft.starters")
        self._buttons: list[QPushButton] = []
        grid = QGridLayout(self)
        grid.setContentsMargins(0, GEOMETRY.micro_gap, 0, 0)
        grid.setHorizontalSpacing(GEOMETRY.control_gap)
        grid.setVerticalSpacing(GEOMETRY.control_gap)
        for index, (reference, glyph) in enumerate(_STARTERS):
            button = QPushButton(self)
            button.setIcon(icon(glyph, color=COLORS.action))
            style_button(button, "secondary", align_left=True)
            button.setMinimumHeight(GEOMETRY.control_height + 8)
            button.clicked.connect(lambda _checked=False, i=index: self.prompt_chosen.emit(self._prompts()[i]))
            identify_repeated_item(button, role="chat.draft.starter", item_reference=reference)
            grid.addWidget(button, index // 2, index % 2)
            self._buttons.append(button)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self.retranslate_ui()

    def _labels(self) -> tuple[str, ...]:
        return (
            self.tr("Find trends in sales data"),
            self.tr("Clean up a spreadsheet"),
            self.tr("Forecast next month"),
            self.tr("Ask my knowledge base"),
        )

    def _prompts(self) -> tuple[str, ...]:
        return (
            self.tr("Analyze the attached sales table: summarize the main trends and point out anything unusual."),
            self.tr(
                "Check the attached table for missing values, duplicates and inconsistent formats, "
                "then give me a cleaned version."
            ),
            self.tr("Forecast next month's figures from the historical data and explain how reliable the forecast is."),
            self.tr("Search my knowledge base for material on this topic and summarize the key points."),
        )

    def retranslate_ui(self) -> None:
        for button, label in zip(self._buttons, self._labels(), strict=True):
            button.setText(label)
            button.setAccessibleName(label)

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate_ui()
        super().changeEvent(event)
