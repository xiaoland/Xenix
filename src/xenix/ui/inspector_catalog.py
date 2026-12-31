"""Shared list controls for the results and task tabs of the inspector."""

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton,
    QSizePolicy, QTableWidget, QWidget,
)

from .design import GEOMETRY, inspector_page_layout, style_button, style_input, style_inspector_list, style_text
from .icons import icon
from .semantic_identity import identify


class CatalogFilters(QWidget):
    """Leave the list in place while its search and filters are expanded."""

    def __init__(self, parent: QWidget, search: QLineEdit, *fields: QComboBox) -> None:
        super().__init__(parent)
        self.heading = QLabel(parent)
        style_text(self.heading, "heading")
        self.toggle = QPushButton(parent)
        style_button(self.toggle, "quiet", compact=True)
        self.toggle.setCheckable(True)
        self.toggle.setMinimumSize(30, 30)
        self.toggle.toggled.connect(self.setVisible)
        self.hide()
        self._search = search
        self._fields = fields
        style_input(search)
        search.setClearButtonEnabled(True)
        layout = inspector_page_layout(self)
        layout.addWidget(search)
        options = QHBoxLayout()
        for field in fields:
            field.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            field.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            options.addWidget(field, 1)
            field.currentIndexChanged.connect(self._update_indicator)
        layout.addLayout(options)
        self.toggle.toggled.connect(self._update_indicator)
        self.toggle.clicked.connect(self._focus_search)
        search.textChanged.connect(self._update_indicator)

    def _focus_search(self, checked: bool) -> None:
        if checked:
            self._search.setFocus()

    def _update_indicator(self) -> None:
        filtered = bool(self._search.text().strip()) or any(field.currentIndex() > 0 for field in self._fields)
        folded = filtered and not self.toggle.isChecked()
        self.toggle.setIcon(icon("ph.funnel-simple" if folded else "ph.magnifying-glass"))
        self.toggle.setText(QCoreApplication.translate("Inspector", "Filtered") if folded else "")

    def set_context(self, title: str, *, browsing: bool) -> None:
        self.heading.setText(title)
        self.heading.setVisible(browsing and bool(title))
        self.toggle.setVisible(browsing)
        label = QCoreApplication.translate("Inspector", "Search and filter")
        self.toggle.setToolTip(label)
        self.toggle.setAccessibleName(label)
        self._update_indicator()


def refresh_action(button: QPushButton, label: str) -> None:
    style_button(button, "quiet", compact=True)
    button.setFixedSize(30, 30)
    button.setIcon(icon("ph.arrow-clockwise"))
    button.setAccessibleName(label)
    button.setToolTip(label)


class InspectorList(QTableWidget):
    """Keep a single, keyboard-navigable row for each entry, with trailing metadata."""

    def __init__(self, parent: QWidget, key: str) -> None:
        super().__init__(0, 2, parent)
        identify(self, key)
        style_inspector_list(self)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setWordWrap(False)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(GEOMETRY.inspector_record_height)
        self.horizontalHeader().hide()
        self.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
