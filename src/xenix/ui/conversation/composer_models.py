"""Model control for explicit and managed conversation model choices."""

from PySide6.QtCore import QCoreApplication, QObject, QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import QComboBox, QLabel, QListView, QWidget

from ...services.ai_providers import ModelDisplay

from ..design import fit_combo, new_combo, style_text
from ..semantic_identity import identify
from .model_menu import CURRENT, PRICE, ModelCatalog, ModelRows, accessible_model


class ComposerModels(QObject):
    selected = Signal(str)

    def __init__(self, parent: QWidget, fixed_model: str | None) -> None:
        super().__init__(parent)
        self._options: list[tuple[str, str]] = []
        self._details: dict[str, ModelDisplay] = {}
        self._catalog: ModelCatalog | None = None
        self._current = ""
        self.widget: QComboBox | QLabel
        if fixed_model:
            self.widget = QLabel(fixed_model)
            style_text(self.widget, "caption")
        else:
            self.widget = new_combo(compact=True)
            self.widget.setObjectName("modelPicker")
            self.widget.setFixedHeight(34)
            self._plain_rows = self.widget.itemDelegate()
            self._model_rows = ModelRows(self.widget)
            self.widget.currentIndexChanged.connect(self._emit_selection)
            self.widget.activated.connect(self._open_catalog)
            identify(self.widget, "chat.composer.model-picker")

    def retranslate(self) -> None:
        if isinstance(self.widget, QComboBox):
            description = QCoreApplication.translate("ChatComposer", "Model for the next turn")
            self.widget.setToolTip(description)
            self.widget.setAccessibleName(description)
            if self._details:
                self.widget.setItemText(self.widget.count() - 1, self.tr("More"))
                for row, (key, label) in enumerate(self._options):
                    text = accessible_model(label, self._details[key].price_level)
                    self.widget.setItemData(row, text, Qt.ItemDataRole.AccessibleTextRole)

    def set_options(
        self, options: list[tuple[str, str]], selected: str | None, details: dict[str, ModelDisplay] | None,
    ) -> bool:
        self._options = list(options)
        if isinstance(self.widget, QLabel):
            return False
        if self._catalog:
            self._catalog.reject()
        current = selected or self.current_key()
        self._details = details if details and all(key in details for key, _ in options) else {}
        view = self.widget.view()
        self.widget.setItemDelegate(self._model_rows if self._details else self._plain_rows)
        with QSignalBlocker(self.widget):
            self.widget.clear()
            for index, (key, label) in enumerate(options):
                self.widget.addItem(label, key)
                self.widget.setItemData(index, label, Qt.ItemDataRole.ToolTipRole)
                if self._details:
                    level = self._details[key].price_level
                    self.widget.setItemData(index, level, PRICE)
                    self.widget.setItemData(index, accessible_model(label, level), Qt.ItemDataRole.AccessibleTextRole)
                    if isinstance(view, QListView):
                        view.setRowHidden(index, index >= 3)
            if self._details:
                self.widget.addItem(self.tr("More"))
            self._current = ""
            if not self.select(current) and options:
                self.select(options[0][0])
        fit_combo(self.widget, 130, 220)
        return True

    def select(self, key: str | None) -> bool:
        if isinstance(self.widget, QLabel):
            return self.current_key() == key
        if not key:
            return False
        index = self.widget.findData(key)
        if index < 0:
            return False
        with QSignalBlocker(self.widget):
            self._current = key
            self.widget.setCurrentIndex(index)
            if self._details:
                for row in range(len(self._options)):
                    self.widget.setItemData(row, row == index, CURRENT)
        return True

    def current_key(self) -> str:
        if isinstance(self.widget, QLabel):
            return self._options[0][0] if self._options else ""
        return self._current

    def set_editable(self, editable: bool) -> None:
        self.widget.setEnabled(bool(self._options) and editable)

    def _emit_selection(self, _index: int) -> None:
        if not isinstance(self.widget, QComboBox):
            return
        key = self.widget.currentData()
        if key and key != self._current:
            self.select(key)
            self.selected.emit(key)

    def _open_catalog(self, index: int) -> None:
        if not self._details or index != len(self._options):
            return
        self.select(self._current)
        catalog = ModelCatalog(self.widget, self._options, self._details, self._current)
        self._catalog = catalog

        def finish(result: int) -> None:
            self._catalog = None
            if result and (row := catalog.listing.currentItem()):
                key = row.data(Qt.ItemDataRole.UserRole)
                if key != self._current and self.select(key):
                    self.selected.emit(key)
            catalog.deleteLater()

        catalog.finished.connect(finish)
        catalog.open()
