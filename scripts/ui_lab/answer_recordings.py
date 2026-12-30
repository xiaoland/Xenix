"""Record the same answer widgets exercised by the interactive-answer tests."""

from pathlib import Path
from typing import Iterator

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QPushButton

from xenix.services.answer_ui import InteractiveAnswer
from xenix.ui.conversation.answer_panel import AnswerPanel
from xenix.ui.conversation.answer_widgets import AnswerTable

from .driver import settle_scenario

FIXTURES = Path("tests/ui/fixtures/answers")
SAMPLES: dict[str, tuple[str, Path, list[int | str]]] = {
    "budget": ("采购预算试算", FIXTURES / "budget.jsx", ["最优解最低预算", "原预算", "收紧到 2,250 元"]),
    "sales": ("门店排名", Path("scripts/ui_lab/sessions/sales.jsx"), ["按增收", "按增幅"]),
    "month": ("退款核对", FIXTURES / "month.jsx", [3, 2, "只看金额变化"]),
}


def changes(name: str, width: int, height: int) -> Iterator[AnswerPanel]:
    title, source, actions = SAMPLES[name]
    panel = AnswerPanel(InteractiveAnswer(title, source.read_text(encoding="utf-8")), None)
    panel.resize(width, height)
    panel.show()

    def ready() -> bool:
        return panel.status == "ready" and any(label.isVisible() for label in panel.findChildren(QLabel))

    try:
        settle_scenario(panel, ready)
        yield panel
        for action in actions:
            if isinstance(action, int):
                table = next(t for t in panel.findChildren(AnswerTable) if t.isVisible())
                item = table.item(action, 0)
                if item is None:
                    raise ValueError(f"Missing table row {action}")
                point = table.visualItemRect(item).center()
                QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=point)
            else:
                button = next(
                    b for b in panel.findChildren(QPushButton) if b.isVisible() and b.accessibleName() == action
                )
                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            settle_scenario(panel, ready)
            yield panel
    finally:
        panel.stop()
        panel.close()
