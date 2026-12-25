"""Model control for explicit and managed conversation model choices."""

from PySide6.QtCore import QCoreApplication, QObject, QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import QComboBox, QLabel, QWidget

from ..design import fit_combo, new_combo, style_text
from ..semantic_identity import identify


class ComposerModels(QObject):
    selected = Signal(str)

    def __init__(self, parent: QWidget, fixed_model: str | None) -> None:
        super().__init__(parent)
        self._options: list[tuple[str, str]] = []
        self.widget: QComboBox | QLabel
        if fixed_model:
            self.widget = QLabel(fixed_model)
            style_text(self.widget, "caption")
        else:
            self.widget = new_combo(compact=True)
            self.widget.setObjectName("modelPicker")
            self.widget.setFixedHeight(34)
            self.widget.currentIndexChanged.connect(self._emit_selection)
            identify(self.widget, "chat.composer.model-picker")

    def retranslate(self) -> None:
        if isinstance(self.widget, QComboBox):
            description = QCoreApplication.translate("ChatComposer", "Model for the next turn")
            self.widget.setToolTip(description)
            self.widget.setAccessibleName(description)

    def set_options(self, options: list[tuple[str, str]], selected: str | None) -> bool:
        self._options = list(options)
        if isinstance(self.widget, QLabel):
            return False
        current = selected or self.current_key()
        with QSignalBlocker(self.widget):
            self.widget.clear()
            for index, (key, label) in enumerate(self._options):
                self.widget.addItem(label, key)
                self.widget.setItemData(index, label, Qt.ItemDataRole.ToolTipRole)
            if current:
                self.select(current)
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
            self.widget.setCurrentIndex(index)
        return True

    def current_key(self) -> str:
        if isinstance(self.widget, QLabel):
            return self._options[0][0] if self._options else ""
        return str(self.widget.currentData() or "")

    def set_editable(self, editable: bool) -> None:
        self.widget.setEnabled(bool(self._options) and editable)

    def _emit_selection(self, _index: int) -> None:
        key = self.current_key()
        if key:
            self.selected.emit(key)
