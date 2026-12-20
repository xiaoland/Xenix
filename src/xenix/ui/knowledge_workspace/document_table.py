"""Knowledge document rows, selection, and content-state labels."""

from collections.abc import Sequence

from PySide6.QtCore import QCoreApplication, QPoint, Qt
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QMenu, QMessageBox, QTableWidget, QTableWidgetItem, QWidget

from ...services.knowledge_service import KnowledgeDocumentSummary
from ..design import style_menu, style_table
from ..dialogs import style_message_box


class KnowledgeDocumentTable(QTableWidget):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(0, 4, parent)
        style_table(self)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.verticalHeader().setVisible(False)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2, 3):
            self.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)

    def show_documents(self, documents: Sequence[KnowledgeDocumentSummary], *, removing_id: int | None) -> None:
        selected_document_id = self.selected_document_id()
        self.setRowCount(len(documents))
        selected_row = -1
        for row_index, document in enumerate(documents):
            values = (
                document.title,
                document.source_format.upper(),
                (
                    QCoreApplication.translate("KnowledgeWorkspaceDialog", "Removing…")
                    if document.document_id == removing_id
                    else self._translated_content_state(document.content_state)
                ),
                document.updated_at.astimezone().strftime("%Y-%m-%d %H:%M"),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, document)
                self.setItem(row_index, column, item)
            if document.document_id == selected_document_id:
                selected_row = row_index
        if selected_row >= 0:
            self.selectRow(selected_row)

    def selected_document_id(self) -> int | None:
        document = self.selected_document()
        return document.document_id if document is not None else None

    def selected_document(self) -> KnowledgeDocumentSummary | None:
        row = self.currentRow()
        return self.document_at_row(row)

    def document_at_row(self, row: int) -> KnowledgeDocumentSummary | None:
        if row < 0:
            return None
        item = self.item(row, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def document_to_delete(self, position: QPoint, *, can_delete: bool) -> KnowledgeDocumentSummary | None:
        item = self.itemAt(position)
        if item is None:
            return None
        document = self.document_at_row(item.row())
        if document is None:
            return None
        self.selectRow(item.row())
        menu = QMenu(self)
        style_menu(menu)
        delete = menu.addAction(QCoreApplication.translate("KnowledgeWorkspaceDialog", "Delete"))
        delete.setEnabled(can_delete)
        return document if menu.exec(self.viewport().mapToGlobal(position)) is delete else None

    def _translated_content_state(self, state: str) -> str:
        return {
            "ready": QCoreApplication.translate("KnowledgeWorkspaceDialog", "Searchable"),
            "processing": QCoreApplication.translate("KnowledgeWorkspaceDialog", "Preparing search content"),
            "no_searchable_text": QCoreApplication.translate("KnowledgeWorkspaceDialog", "No searchable text"),
            "needs_attention": QCoreApplication.translate("KnowledgeWorkspaceDialog", "Needs attention"),
        }.get(state, QCoreApplication.translate("KnowledgeWorkspaceDialog", "Unknown status"))


def confirm_document_removal(parent: QWidget, title: str) -> bool:
    message = QMessageBox(parent)
    message.setIcon(QMessageBox.Icon.Warning)
    message.setWindowTitle(QCoreApplication.translate("KnowledgeWorkspaceDialog", "Delete document"))
    message.setText(
        QCoreApplication.translate("KnowledgeWorkspaceDialog", 'Delete “%1” from the Knowledge Library?').replace("%1", title)
    )
    message.setInformativeText(
        QCoreApplication.translate(
            "KnowledgeWorkspaceDialog",
            "Xenix will remove its imported copy, search data, and related "
            "task entries. The original file will remain unchanged. "
            "This action cannot be undone.",
        ),
    )
    delete_button = message.addButton(
        QCoreApplication.translate("KnowledgeWorkspaceDialog", "Delete"), QMessageBox.ButtonRole.DestructiveRole,
    )
    cancel_button = message.addButton(QMessageBox.StandardButton.Cancel)
    message.setDefaultButton(cancel_button)
    style_message_box(message)
    message.exec()
    return message.clickedButton() is delete_button
