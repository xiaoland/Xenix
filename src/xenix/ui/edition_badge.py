"""A quiet "Enterprise" mark beside the product name in the enterprise edition."""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QLabel, QSizePolicy, QWidget

from ..edition import enterprise_label, is_enterprise
from .design import COLORS, GEOMETRY, style_text
from .semantic_identity import identify


class EditionBadge(QLabel):
    """Shown only in the enterprise edition."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        identify(self, "edition.badge")
        style_text(self, "caption")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setStyleSheet(
            f"QLabel {{ color: {COLORS.muted}; border: 1px solid {COLORS.control_stroke};"
            f" border-radius: {GEOMETRY.control_radius}px; padding: 1px 6px; }}"
        )
        self.setVisible(is_enterprise())
        self.setText(enterprise_label())

    def setVisible(self, visible: bool) -> None:
        super().setVisible(visible and is_enterprise())

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.setText(enterprise_label())
        super().changeEvent(event)
