"""Translate the Knowledge Workspace footer's service status."""

from PySide6.QtCore import QCoreApplication

from ...services.knowledge_workspace_service import KnowledgeWorkspaceStatus


def workspace_status_text(status: KnowledgeWorkspaceStatus) -> str:
    index = status.indexes
    keyword = _translated_index_state(index.keyword_state) if index else QCoreApplication.translate("KnowledgeWorkspaceDialog", "Unavailable")
    vector = _translated_index_state(index.text_vector_state) if index else QCoreApplication.translate("KnowledgeWorkspaceDialog", "Unavailable")
    ocr = _translated_ocr_state(str(status.ocr.state))
    return (
        QCoreApplication.translate("KnowledgeWorkspaceDialog", "OCR: %1, Keyword: %2, Text vectors: %3")
        .replace("%1", ocr)
        .replace("%2", keyword)
        .replace("%3", vector)
    )


def _translated_ocr_state(state: str) -> str:
    return {
        "ready": QCoreApplication.translate("KnowledgeWorkspaceDialog", "Ready"),
        "checking": QCoreApplication.translate("KnowledgeWorkspaceDialog", "Checking"),
        "not_installed": QCoreApplication.translate("KnowledgeWorkspaceDialog", "Not installed"),
        "repair_required": QCoreApplication.translate("KnowledgeWorkspaceDialog", "Repair required"),
        "installing": QCoreApplication.translate("KnowledgeWorkspaceDialog", "Installing"),
        "failed": QCoreApplication.translate("KnowledgeWorkspaceDialog", "Needs attention"),
    }.get(state, QCoreApplication.translate("KnowledgeWorkspaceDialog", "Unavailable"))

def _translated_index_state(state: str) -> str:
    return {
        "ready": QCoreApplication.translate("KnowledgeWorkspaceDialog", "Ready"),
        "building": QCoreApplication.translate("KnowledgeWorkspaceDialog", "Building"),
        "needs_rebuild": QCoreApplication.translate("KnowledgeWorkspaceDialog", "Needs rebuild"),
        "unavailable": QCoreApplication.translate("KnowledgeWorkspaceDialog", "Unavailable"),
        "needs_attention": QCoreApplication.translate("KnowledgeWorkspaceDialog", "Needs attention"),
    }.get(state, QCoreApplication.translate("KnowledgeWorkspaceDialog", "Unknown status"))
